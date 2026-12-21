import { randomUUID } from "node:crypto";
import { projectNodes } from "./capabilities.js";
import type { ConfigStore } from "./config-store.js";
import type { CoreClient } from "./core-client.js";
import type { SidecarClient } from "./sidecar-client.js";
import type { Settings } from "./settings.js";
import type { CoreBinding, ProjectedEntity, SidecarSnapshot } from "./types.js";

interface PendingRemoval {
  entity: ProjectedEntity;
  eventId: string;
  binding: CoreBinding | undefined;
  attempts: number;
  sending: boolean;
}

export class Reconciler {
  readonly #entities = new Map<string, ProjectedEntity>();
  readonly #removals = new Map<string, PendingRemoval>();
  #cursor = 0;
  #streamId: string | undefined;
  #timer: NodeJS.Timeout | undefined;
  #lastError: string | undefined;
  #lastDeliveryError: string | undefined;
  #lastReconciledAt: string | undefined;
  #consecutiveFailures = 0;
  #nextRetryAt: string | undefined;

  constructor(
    private readonly sidecar: SidecarClient,
    private readonly configs: ConfigStore,
    private readonly core: CoreClient,
    private readonly intervalMs: number,
  ) {}

  entities(): ProjectedEntity[] {
    return [...this.#entities.values()].map((entity) => this.#config(entity)?.enabled === true
      ? entity : { ...entity, available_commands: [] }).sort((a, b) => a.id.localeCompare(b.id));
  }

  async singleOwner(hash: string, nodeId: string, endpoints: number[]): Promise<boolean> {
    const configs = this.configs.list().filter((item) => item.controller_identity_hash === hash && item.node_id === nodeId);
    if (!endpoints.length || endpoints.length !== configs.length || new Set(endpoints).size !== endpoints.length
      || !configs.every((config) => endpoints.includes(config.endpoint_id))) return false;
    return this.core.singleOwner(hash, nodeId, configs);
  }
  status() {
    return {
      connected: !this.#lastError,
      stream_id: this.#streamId ?? null,
      cursor: this.#cursor,
      last_reconciled_at: this.#lastReconciledAt ?? null,
      last_error: this.#lastError ? "sidecar_unavailable" : null,
      delivery_error: this.#lastDeliveryError || this.#removals.size ? "core_delivery_failed" : null,
      entity_count: this.#entities.size,
      stale: Boolean(this.#lastError && this.#lastReconciledAt),
      consecutive_failures: this.#consecutiveFailures,
      next_retry_at: this.#nextRetryAt ?? null,
    };
  }

  async start(runtime?: Settings): Promise<void> {
    if (runtime) {
      this.sidecar.assertBinding(runtime);
      this.core.assertBinding(runtime);
    }
    await this.configs.load(runtime);
    try {
      const snapshot = await this.sidecar.snapshot();
      await this.configs.reconcileAbsence(snapshot);
      await this.fullSnapshot(snapshot);
    } catch (error) {
      this.#lastError = error instanceof Error ? error.message : String(error);
    }
    this.#schedulePoll(this.intervalMs);
  }

  stop(): void { if (this.#timer) clearInterval(this.#timer); this.#timer = undefined; }

  async fullSnapshot(snapshot?: SidecarSnapshot): Promise<void> {
    const current = snapshot ?? await this.sidecar.snapshot();
    const before = [...this.#entities.values()];
    const changed = this.#applySnapshot(current);
    for (const id of this.#entities.keys()) this.#removals.delete(id);
    for (const entity of before) {
      if (this.#entities.has(entity.id)) continue;
      const config = this.#config(entity);
      if (!config) continue;
      if (this.#removals.size >= 128) this.#removals.delete(this.#removals.keys().next().value!);
      this.#removals.set(entity.id, {
        entity, eventId: randomUUID(), binding: config.core, attempts: 0, sending: false,
      });
    }
    try {
      await Promise.all([
        ...changed.flatMap(({ entity, previous }) => [
          this.core.telemetry(entity),
          ...(previous ? [this.core.stateChanged(entity, previous.state, this.#config(entity)?.core)] : []),
        ]),
        this.#flushRemovals(),
      ]);
      this.#lastDeliveryError = undefined;
    } catch (error) {
      this.#lastDeliveryError = error instanceof Error ? error.message : String(error);
    }
  }

  async poll(): Promise<void> {
    try {
      const page = await this.sidecar.events(this.#cursor);
      if (page.stream_id !== this.#streamId || page.gap) {
        await this.fullSnapshot();
        return;
      }
      if (page.events.length > 0) await this.fullSnapshot();
      else {
        this.#cursor = page.next_cursor;
        await this.#flushRemovals();
      }
      this.#lastError = undefined;
      this.#consecutiveFailures = 0;
      this.#nextRetryAt = undefined;
    } catch (error) {
      this.#lastError = error instanceof Error ? error.message : String(error);
      this.#consecutiveFailures += 1;
      throw error;
    }
  }

  async deliverTelemetry(): Promise<Array<{ entity_id: string; delivery: string }>> {
    return Promise.all(this.entities().map(async (entity) => ({ entity_id: entity.id, delivery: await this.core.telemetry(entity) })));
  }

  #config({ metadata }: ProjectedEntity) {
    return this.configs.get(metadata.controller_identity_hash, metadata.node_id, metadata.endpoint_id);
  }

  async #flushRemovals(): Promise<void> {
    await Promise.all([...this.#removals].map(async ([id, pending]) => {
      if (pending.sending) return;
      const { entity, eventId } = pending;
      const config = this.#config(entity);
      if (!config || (pending.binding && pending.binding.config_id !== config.core?.config_id)) {
        this.#removals.delete(id);
        return;
      }
      // A disable during validation may precede Core's saved-config replay.
      pending.binding ??= config.core;
      pending.attempts++;
      if (!pending.binding) {
        if (pending.attempts >= 5) this.#removals.delete(id);
        return;
      }
      pending.sending = true;
      try {
        await this.core.stateChanged({ ...entity, state: { connected: false, removed: true } },
          entity.state, pending.binding, eventId);
        if (this.#removals.get(id) === pending) this.#removals.delete(id);
      } catch {
        if (pending.attempts >= 5 && this.#removals.get(id) === pending) {
          this.#removals.delete(id);
          this.#lastDeliveryError = "removal_delivery_exhausted";
        }
      } finally {
        pending.sending = false;
      }
    }));
  }

  #applySnapshot(snapshot: SidecarSnapshot): Array<{ entity: ProjectedEntity; previous?: ProjectedEntity }> {
    const next = new Map<string, ProjectedEntity>();
    const entities = projectNodes(snapshot.nodes, snapshot.controller.identity_hash, (nodeId, endpointId) => {
      return this.configs.get(snapshot.controller.identity_hash, nodeId, endpointId)?.alias;
    });
    for (const entity of entities) {
      const config = this.#config(entity);
      if (config?.enabled !== false) next.set(entity.id, entity);
    }
    const changed = [...next.values()].flatMap((entity) => {
      const previous = this.#entities.get(entity.id);
      if (previous !== undefined && JSON.stringify(previous.state) === JSON.stringify(entity.state)) return [];
      return [{ entity, ...(previous ? { previous } : {}) }];
    });
    this.#entities.clear();
    for (const [id, entity] of next) this.#entities.set(id, entity);
    this.#streamId = snapshot.stream_id;
    this.#cursor = snapshot.latest_sequence;
    this.#lastReconciledAt = new Date().toISOString();
    this.#lastError = undefined;
    this.#consecutiveFailures = 0;
    this.#nextRetryAt = undefined;
    return changed;
  }

  #schedulePoll(delayMs: number): void {
    if (this.#timer) clearTimeout(this.#timer);
    this.#nextRetryAt = new Date(Date.now() + delayMs).toISOString();
    this.#timer = setTimeout(async () => {
      try { await this.poll(); } catch { /* Last-good state remains available while health is degraded. */ }
      const backoff = Math.min(this.intervalMs * (2 ** Math.min(this.#consecutiveFailures, 5)), 60_000);
      this.#schedulePoll(backoff);
    }, delayMs);
    this.#timer.unref();
  }
}
