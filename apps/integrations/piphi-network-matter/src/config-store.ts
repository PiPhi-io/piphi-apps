import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import type { EndpointConfig, SidecarSnapshot } from "./types.js";
import { uuid, type Settings } from "./settings.js";

interface Departure {
  controller_identity_hash: string;
  node_id: string;
  enrollment_id?: string;
}

const key = (controllerIdentityHash: string, nodeId: string, endpointId: number) => (
  JSON.stringify([controllerIdentityHash, nodeId, endpointId])
);

export class ConfigStore {
  readonly #items = new Map<string, EndpointConfig>();
  #pending: Departure[] = [];
  constructor(private readonly path: string) {}

  async load(runtime?: Settings): Promise<void> {
    try {
      const stored = JSON.parse(await readFile(this.path, "utf8"));
      const items: EndpointConfig[] = Array.isArray(stored) ? stored : stored.endpoints;
      const pending: Departure[] = Array.isArray(stored) ? [] : stored.pending;
      if (!Array.isArray(pending) || pending.some((p) => !p.controller_identity_hash || !p.node_id)) {
        throw new Error("Invalid pending Matter departure state");
      }
      const next = new Map<string, EndpointConfig>();
      for (const item of items) {
        if (runtime && (item?.core?.container_id !== runtime.coreContainerId
          || item.core.integration_id !== runtime.coreIntegrationId
          || typeof item.core.config_id !== "string" || !uuid.test(item.core.config_id))) {
          throw new Error("Invalid restored Matter Core binding");
        }
        if (!item.controller_identity_hash || !item.node_id || !Number.isInteger(item.endpoint_id)) continue;
        const endpoint = key(item.controller_identity_hash, item.node_id, item.endpoint_id);
        if (next.has(endpoint)) throw new Error("Duplicate restored Matter endpoint");
        next.set(endpoint, item);
      }
      this.#replace(next);
      this.#pending = pending;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }

  list(): EndpointConfig[] { return [...this.#items.values()]; }
  pending(hash: string, nodeId: string) {
    return this.#pending.find((p) => p.controller_identity_hash === hash && p.node_id === nodeId);
  }

  async reconcileAbsence(snapshot: SidecarSnapshot): Promise<void> {
    if (snapshot.controller.connected !== true) return;
    const pending = this.#pending.filter((p) => p.controller_identity_hash !== snapshot.controller.identity_hash
      || snapshot.nodes.some((node) => node.node_id === p.node_id));
    if (pending.length !== this.#pending.length) await this.save(this.#items, pending);
  }

  get(controllerIdentityHash: string, nodeId: string, endpointId: number): EndpointConfig | undefined {
    return this.#items.get(key(controllerIdentityHash, nodeId, endpointId));
  }

  async set(item: EndpointConfig): Promise<EndpointConfig> {
    const normalized: EndpointConfig = {
      controller_identity_hash: item.controller_identity_hash,
      node_id: item.node_id,
      endpoint_id: item.endpoint_id,
      enabled: item.enabled,
      ...(item.core ? { core: item.core } : {}),
      ...(item.alias?.trim() ? { alias: item.alias.trim() } : {}),
    };
    const next = new Map(this.#items);
    next.set(key(item.controller_identity_hash, item.node_id, item.endpoint_id), normalized);
    await this.save(next);
    this.#replace(next);
    return normalized;
  }

  async beginDeparture(departure: Departure): Promise<number> {
    const { node_id: nodeId, controller_identity_hash: controllerIdentityHash } = departure;
    let removed = 0;
    const next = new Map(this.#items);
    for (const [itemKey, item] of next) {
      if (item.node_id !== nodeId || item.controller_identity_hash !== controllerIdentityHash) continue;
      next.delete(itemKey);
      removed += 1;
    }
    // Revoke every endpoint and record the operation in the same atomic rename.
    await this.save(next, [...this.#pending, departure]);
    this.#replace(next);
    return removed;
  }

  async delete(controllerIdentityHash: string, nodeId: string, endpointId: number): Promise<boolean> {
    const next = new Map(this.#items);
    const removed = next.delete(key(controllerIdentityHash, nodeId, endpointId));
    if (removed) { await this.save(next); this.#replace(next); }
    return removed;
  }

  private async save(items: Map<string, EndpointConfig>, pending = this.#pending): Promise<void> {
    await mkdir(dirname(this.path), { recursive: true, mode: 0o700 });
    const temporary = `${this.path}.tmp`;
    const endpoints = [...items.values()];
    const state = pending.length ? { endpoints, pending } : endpoints;
    await writeFile(temporary, `${JSON.stringify(state, null, 2)}\n`, { mode: 0o600 });
    await rename(temporary, this.path);
    this.#pending = pending;
  }

  #replace(items: Map<string, EndpointConfig>): void {
    this.#items.clear();
    for (const [itemKey, item] of items) this.#items.set(itemKey, item);
  }
}
