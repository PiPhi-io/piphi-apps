import { randomUUID } from "node:crypto";
import { access, mkdir, open, readFile, rename, unlink, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { isSupportedCommand, normalizeNode } from "./capabilities.js";
import { EventCursorExpiredError, MatterEventJournal } from "./event-journal.js";
import type { MatterSettings } from "./settings.js";
import type {
  ConfiguredEndpoint,
  JsonObject,
  MatterBackend,
  MatterEndpoint,
  MatterEvent,
} from "./types.js";

const THREAD_DATASET_PENDING_MARKER = ".piphi-thread-dataset-pending";
const MAX_CONCURRENT_COMMANDS = 16;

// A departed ID stays fenced until explicit commissioning assigns a fresh generation.
type Enrollment = { state: "departed" } | { state: "active"; id: string };
type State = {
  configs: Map<string, ConfiguredEndpoint>;
  enrollments: Map<string, Enrollment>;
  forgotten: Set<string>;
};

export class MatterSidecarService {
  #state: State = { configs: new Map(), enrollments: new Map(), forgotten: new Set() };
  #writes = Promise.resolve();
  readonly #departing = new Set<string>();
  readonly #forgetting = new Set<string>();
  readonly #eventJournal = new MatterEventJournal();
  #startedAt: string | undefined;
  #lastError: string | undefined;
  #unsubscribe: (() => void) | undefined;
  #backupQuiesced = false;
  #networkProvisioning = false;
  #activeCommands = 0;
  #writing = false;

  constructor(
    readonly backend: MatterBackend,
    readonly settings: MatterSettings,
  ) {}

  async start(): Promise<void> {
    if (this.#startedAt) return;
    await this.#loadConfigs();
    this.#unsubscribe = this.backend.onEvent((event) => this.#recordEvent(event));
    try {
      await this.backend.start();
      await this.backend.clearTemporaryWifiCredentials("piphi-provision-");
      if (await this.#threadDatasetCleanupPending()) {
        await this.backend.clearThreadDataset();
        await this.#clearThreadDatasetPending();
      }
      this.#startedAt = new Date().toISOString();
      this.#lastError = undefined;
    } catch (error) {
      this.#lastError = safeMessage(error);
      throw error;
    }
  }

  async stop(): Promise<void> {
    this.#unsubscribe?.();
    this.#unsubscribe = undefined;
    await this.backend.stop();
    this.#startedAt = undefined;
    this.#backupQuiesced = false;
  }

  async quiesceForBackup(): Promise<JsonObject> {
    if (this.#backupQuiesced) return { quiesced: true, already_quiesced: true };
    await this.backend.quiesce();
    this.#backupQuiesced = true;
    this.#recordEvent({
      id: randomUUID(),
      type: "backend.backup_quiesced",
      timestamp: new Date().toISOString(),
      payload: {},
    });
    return { quiesced: true, already_quiesced: false };
  }

  async resumeAfterBackup(): Promise<JsonObject> {
    if (!this.#backupQuiesced) return { resumed: true, already_running: this.backend.connected };
    await this.backend.resume();
    this.#backupQuiesced = false;
    this.#recordEvent({
      id: randomUUID(),
      type: "backend.backup_resumed",
      timestamp: new Date().toISOString(),
      payload: {},
    });
    return { resumed: true, already_running: false };
  }

  snapshot(): JsonObject {
    return {
      running: Boolean(this.#startedAt),
      backend_connected: this.backend.connected,
      backend: "matterjs-server",
      backend_details: this.backend.diagnostics(),
      started_at: this.#startedAt ?? null,
      configured_endpoint_count: this.#state.configs.size,
      queued_event_count: this.#eventJournal.size,
      dropped_event_count: this.#eventJournal.dropped,
      malformed_event_count: this.#eventJournal.malformed,
      event_stream_id: this.#eventJournal.streamId,
      latest_event_sequence: this.#eventJournal.latestSequence,
      backup_quiesced: this.#backupQuiesced,
      active_command_count: this.#activeCommands,
      command_capacity: MAX_CONCURRENT_COMMANDS,
      last_error: this.#lastError ?? null,
    };
  }

  async discover(nodeId?: string): Promise<MatterEndpoint[]> {
    const nodes = nodeId ? [await this.backend.getNode(nodeId)] : await this.backend.listNodes();
    return nodes.flatMap(normalizeNode);
  }

  async discoverCommissionables(timeoutSeconds: number) {
    return this.backend.discoverCommissionables(timeoutSeconds);
  }

  async commission(setupCode: string, networkOnly = false): Promise<MatterEndpoint[]> {
    if (!setupCode.trim()) throw new Error("setup_payload is required");
    if (this.#networkProvisioning || this.#departing.size) throw statusError(409, "network_provisioning_in_progress");
    this.#networkProvisioning = true;
    try {
      const node = await this.backend.commissionWithCode(setupCode.trim(), networkOnly);
      return await this.#commitCommissionedNode(node);
    } finally {
      this.#networkProvisioning = false;
    }
  }

  async provisionWifi(setupCode: string, ssid: string, credentials: string): Promise<MatterEndpoint[]> {
    if (!this.settings.enableBle) throw statusError(503, "ble_commissioning_disabled");
    if (!setupCode.trim()) throw statusError(400, "setup_payload_required");
    if (!validSsid(ssid)) throw statusError(400, "wifi_ssid_invalid");
    if (!credentials || Buffer.byteLength(credentials, "utf8") > 256) {
      throw statusError(400, "wifi_credentials_invalid");
    }
    if (this.#networkProvisioning || this.#departing.size) throw statusError(409, "network_provisioning_in_progress");

    this.#networkProvisioning = true;
    const credentialId = `piphi-provision-${randomUUID()}`;
    let stored = false;
    let operationFailed = false;
    try {
      await this.backend.setWifiCredentials(ssid, credentials, credentialId);
      stored = true;
      const node = await this.backend.commissionWithCode(setupCode.trim(), false, {
        wifiCredentialsId: credentialId,
        discoveryTimeoutSeconds: 180,
        timeoutMs: 300_000,
      });
      return await this.#commitCommissionedNode(node);
    } catch (error) {
      operationFailed = true;
      throw error;
    } finally {
      try {
        if (stored) await this.backend.clearWifiCredentials(credentialId);
      } catch {
        this.#lastError = "Temporary Wi-Fi credential cleanup failed";
        if (!operationFailed) throw statusError(500, "wifi_credential_cleanup_failed");
      } finally {
        this.#networkProvisioning = false;
      }
    }
  }

  async listRegistry(): Promise<JsonObject[]> {
    return (await this.discover()).map((endpoint) => ({
      node_id: endpoint.nodeId,
      enrollment_id: this.#enrollmentId(endpoint.nodeId),
      endpoint_id: endpoint.endpointId,
      name: endpoint.name,
      device_types: endpoint.deviceTypes,
      capabilities: endpoint.capabilities,
      command_bindings: endpoint.commandBindings,
    }));
  }

  #enrollmentId(nodeId: string): string | undefined {
    const entry = this.#state.enrollments.get(nodeId);
    return entry?.state === "active" ? entry.id : undefined;
  }

  isDeparted(nodeId: string): boolean {
    return this.#departing.has(nodeId) || this.#state.enrollments.get(nodeId)?.state === "departed";
  }

  isForgotten(nodeId: string, endpointId: number): boolean {
    const key = keyFor(nodeId, endpointId);
    return this.#forgetting.has(key) || this.#state.forgotten.has(key);
  }

  #assertActive(nodeId: string): void {
    if (this.isDeparted(nodeId)) throw statusError(409, "matter_departure_pending");
  }

  async removeNode(nodeId: string, enrollmentId?: string): Promise<void> {
    if (this.#networkProvisioning || this.#departing.has(nodeId)) throw statusError(409, "matter_operation_in_progress");
    const retry = this.#state.enrollments.get(nodeId)?.state === "departed";
    if (!retry && enrollmentId !== this.#enrollmentId(nodeId)) throw statusError(409, "matter_enrollment_mismatch");
    this.#departing.add(nodeId);
    try {
      if (!retry) await this.#update(({ configs, enrollments }) => {
        enrollments.set(nodeId, { state: "departed" });
        for (const [key, config] of configs) if (config.node_id === nodeId) configs.delete(key);
      });
      // A crash or lost reply is indistinguishable from a completed removal.
      // A retry can verify absence, never dispatch a second physical operation.
      const present = async () => (await this.backend.listNodes()).some(node => node.nodeId === nodeId);
      try {
        if (!(await present())) return;
        if (!retry) {
          await this.backend.removeNode(nodeId);
          if (!(await present())) return;
        }
      } catch {
        // A failed inventory check is also ambiguous.
      }
      throw Object.assign(statusError(409, "matter_departure_pending"), { code: "matter_departure_pending" });
    } finally {
      this.#departing.delete(nodeId);
    }
  }

  listConfigs(): ConfiguredEndpoint[] {
    return [...this.#state.configs.values()].sort((a, b) => keyFor(a.node_id, a.endpoint_id).localeCompare(keyFor(b.node_id, b.endpoint_id)));
  }

  async configure(nodeId: string, endpointId: number, alias?: string): Promise<ConfiguredEndpoint> {
    this.#assertActive(nodeId);
    const key = keyFor(nodeId, endpointId);
    const previous = this.#state.configs.get(key);
    const generation = this.#enrollmentId(nodeId);
    const endpoint = (await this.discover(nodeId)).find((item) => item.nodeId === nodeId && item.endpointId === endpointId);
    if (!endpoint) throw new Error(`Matter endpoint ${nodeId}/${endpointId} was not found`);
    const configured: ConfiguredEndpoint = {
      node_id: nodeId,
      endpoint_id: endpointId,
      ...(alias?.trim() ? { alias: alias.trim() } : {}),
      enabled: true,
      preferred_source: "matter",
    };
    await this.#update(({ configs, forgotten }) => {
      this.#assertActive(nodeId);
      if (generation !== this.#enrollmentId(nodeId)) throw statusError(409, "matter_enrollment_mismatch");
      if (this.#forgetting.has(key) || configs.get(key) !== previous) throw statusError(409, "matter_config_changed");
      forgotten.delete(key);
      configs.set(key, configured);
    });
    return configured;
  }

  async removeConfig(nodeId: string, endpointId: number): Promise<boolean> {
    const key = keyFor(nodeId, endpointId);
    if (this.#forgetting.has(key)) throw statusError(409, "matter_operation_in_progress");
    this.#forgetting.add(key);
    try {
      let removed = false;
      await this.#update(({ configs, forgotten }) => {
        removed = configs.delete(key);
        if (removed) forgotten.add(key);
      });
      return removed;
    } finally {
      this.#forgetting.delete(key);
    }
  }

  async telemetry(): Promise<JsonObject[]> {
    const endpoints = await this.discover();
    const byKey = new Map(endpoints.map((endpoint) => [keyFor(endpoint.nodeId, endpoint.endpointId), endpoint]));
    const sampledAt = new Date().toISOString();
    return this.listConfigs().filter((config) => config.enabled).map((config) => {
      const endpoint = byKey.get(keyFor(config.node_id, config.endpoint_id));
      if (!endpoint) {
        return { ...config, config_key: keyFor(config.node_id, config.endpoint_id), read_failed: true, sampled_at: sampledAt, error: "Endpoint unavailable" };
      }
      return { ...config, config_key: keyFor(config.node_id, config.endpoint_id), read_failed: false, sampled_at: sampledAt, state: endpoint.state };
    });
  }

  async entities(): Promise<JsonObject> {
    const endpoints = await this.discover();
    return {
      entities: endpoints.map((endpoint) => ({
        id: keyFor(endpoint.nodeId, endpoint.endpointId),
        device_id: keyFor(endpoint.nodeId, endpoint.endpointId),
        name: this.#state.configs.get(keyFor(endpoint.nodeId, endpoint.endpointId))?.alias ?? endpoint.name,
        device_class: deviceClass(endpoint.capabilities),
        capabilities: endpoint.capabilities,
        available_commands: endpoint.commandBindings,
        state: endpoint.state,
        metadata: endpoint.metadata,
      })),
    };
  }

  #controllerIdentity(): string | undefined {
    const server = this.backend.diagnostics().server as JsonObject | null;
    const identity = server?.controller_identity_hash;
    return this.backend.connected && typeof identity === "string" && identity.trim() ? identity : undefined;
  }

  async invoke(nodeId: string, endpointId: number, command: string, args: JsonObject, expectedController?: string): Promise<JsonObject> {
    this.#assertActive(nodeId);
    if (this.isForgotten(nodeId, endpointId)) throw statusError(409, "matter_endpoint_forgotten");
    const key = keyFor(nodeId, endpointId);
    const config = this.#state.configs.get(key);
    const generation = this.#enrollmentId(nodeId);
    if (this.#activeCommands >= MAX_CONCURRENT_COMMANDS) throw statusError(429, "matter_command_capacity_exhausted");
    const write = command !== "refresh";
    if (write && this.#writing) throw statusError(409, "matter_write_in_progress");
    if (write) this.#writing = true;
    this.#activeCommands += 1;
    try {
      if (!isSupportedCommand(command)) throw new Error(`Unsupported command: ${command}`);
      const endpoint = (await this.discover(nodeId)).find((item) => item.nodeId === nodeId && item.endpointId === endpointId);
      this.#assertActive(nodeId);
      // Config objects survive unrelated writes, but not forget followed by reconfiguration.
      if (this.isForgotten(nodeId, endpointId) || config !== this.#state.configs.get(key)) {
        throw statusError(409, "matter_config_changed");
      }
      if (generation !== this.#enrollmentId(nodeId)) throw statusError(409, "matter_enrollment_mismatch");
      if (!endpoint) throw new Error(`Matter endpoint ${nodeId}/${endpointId} was not found`);
      if (!endpoint.commandBindings.includes(command)) throw new Error(`Command ${command} is unavailable for ${nodeId}/${endpointId}`);
      if (command !== "refresh" && Object.keys(args).length > 0) throw new Error(`${command} does not accept arguments`);
      const target = { node_id: nodeId, endpoint_id: endpointId, command };
      if (command === "refresh") {
        const result = await this.backend.invoke(nodeId, endpointId, command, args);
        return { ok: true, ...target, result: result ?? null };
      }
      const controller = this.#controllerIdentity();
      if (!controller || endpoint.state.connected !== true || (expectedController !== undefined && expectedController !== controller)) {
        throw new Error("matter_target_unavailable");
      }
      const targetCurrent = () => this.#controllerIdentity() === controller && !this.isDeparted(nodeId)
        && !this.isForgotten(nodeId, endpointId) && config === this.#state.configs.get(key)
        && generation === this.#enrollmentId(nodeId);
      try {
        // Keep the guard until the actual read settles, even if dispatch timed out.
        let acknowledged = false;
        try {
          await this.backend.invoke(nodeId, endpointId, command, args);
          acknowledged = true;
        } catch { /* An ambiguous dispatch still requires observation. */ }
        if (!targetCurrent()) throw new Error("matter_target_unavailable");
        const value = await this.backend.readOnOff(nodeId, endpointId);
        if (!acknowledged || value !== (command === "turn_on") || !targetCurrent()) throw new Error("matter_readback_mismatch");
        return { ok: true, ...target, readback: { controller_identity_hash: controller, path: `${endpointId}/6/0`, value } };
      } catch {
        // The ledger persists nonretryable failures; never repeat a possibly applied write.
        throw new Error("matter_write_unconfirmed");
      }
    } finally {
      if (write) this.#writing = false;
      this.#activeCommands -= 1;
    }
  }

  events(after?: string): MatterEvent[] {
    return this.#eventJournal.legacyEvents(after);
  }

  eventPage(after?: string): JsonObject {
    const events = this.events(after);
    return {
      events,
      oldest_cursor: events[0]?.id ?? null,
      latest_cursor: events.at(-1)?.id ?? null,
      dropped_event_count: this.#eventJournal.dropped,
    };
  }

  transportEvents(after: number, limit: number): JsonObject {
    return this.#eventJournal.page(after, limit);
  }

  async transportSnapshot(): Promise<JsonObject> {
    const nodes = (await this.backend.listNodes()).map(publicNodeSnapshot);
    const backendDetails = this.backend.diagnostics();
    const server = backendDetails.server && typeof backendDetails.server === "object"
      ? backendDetails.server as JsonObject
      : {};
    return {
      schema_version: "piphi.matter.snapshot.v1",
      generated_at: new Date().toISOString(),
      stream_id: this.#eventJournal.streamId,
      latest_sequence: this.#eventJournal.latestSequence,
      dropped_event_count: this.#eventJournal.dropped,
      controller: {
        connected: this.backend.connected,
        identity_hash: server.controller_identity_hash ?? null,
        sdk_version: server.sdk_version ?? null,
        schema_version: server.schema_version ?? null,
      },
      nodes,
    };
  }

  #recordEvent(event: MatterEvent): void {
    try { this.#eventJournal.append(event); } catch { this.#lastError = "Malformed backend event rejected"; }
  }

  get #configPath(): string {
    return join(this.settings.storageDir, "piphi-configured-endpoints.json");
  }

  async #loadConfigs(): Promise<void> {
    try {
      const saved = JSON.parse(await readFile(this.#configPath, "utf8")) as ConfiguredEndpoint[] | {
        configs: ConfiguredEndpoint[]; enrollments: Record<string, Enrollment>; forgotten?: string[];
      };
      const records = Array.isArray(saved) ? saved : saved.configs;
      const enrollments = new Map(Array.isArray(saved) ? [] : Object.entries(saved.enrollments));
      const forgotten = Array.isArray(saved) || saved.forgotten === undefined ? [] : saved.forgotten;
      if (!Array.isArray(forgotten) || forgotten.some(key => typeof key !== "string" || !/^.+:\d+$/.test(key))) {
        throw new Error("Invalid Matter forgotten endpoints");
      }
      for (const entry of enrollments.values()) {
        if (entry.state !== "departed" && !(entry.state === "active" && typeof entry.id === "string" && entry.id)) {
          throw new Error("Invalid Matter enrollment state");
        }
      }
      this.#state = {
        configs: new Map(records.map(record => [keyFor(record.node_id, record.endpoint_id), record])),
        enrollments,
        forgotten: new Set(forgotten),
      };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }

  // Serialize only local commits. Never roll back another node's work after a backend await.
  #update(change: (draft: State) => void): Promise<void> {
    const write = this.#writes.then(async () => {
      const draft = {
        configs: new Map(this.#state.configs),
        enrollments: new Map(this.#state.enrollments),
        forgotten: new Set(this.#state.forgotten),
      };
      change(draft);
      const configs = [...draft.configs.values()];
      const saved = draft.enrollments.size || draft.forgotten.size
        ? { configs, enrollments: Object.fromEntries(draft.enrollments), forgotten: [...draft.forgotten] }
        : configs;
      await mkdir(this.settings.storageDir, { recursive: true, mode: 0o700 });
      const temporary = `${this.#configPath}.tmp`;
      await writeFile(temporary, `${JSON.stringify(saved, null, 2)}\n`, { mode: 0o600, flush: true });
      await rename(temporary, this.#configPath);
      this.#state = draft;
      if (process.platform === "linux") {
        const directory = await open(this.settings.storageDir, "r");
        try { await directory.sync(); } finally { await directory.close(); }
      }
    });
    this.#writes = write.catch(() => {});
    return write;
  }

  async #commitCommissionedNode(node: Awaited<ReturnType<MatterBackend["commissionWithCode"]>>): Promise<MatterEndpoint[]> {
    const endpoints = normalizeNode(node);
    try {
      await this.#update(({ configs, enrollments, forgotten }) => {
        if (enrollments.has(node.nodeId)) enrollments.set(node.nodeId, { state: "active", id: randomUUID() });
        for (const key of forgotten) if (key.slice(0, key.lastIndexOf(":")) === node.nodeId) forgotten.delete(key);
        for (const endpoint of endpoints) {
          configs.set(keyFor(endpoint.nodeId, endpoint.endpointId), {
            node_id: endpoint.nodeId, endpoint_id: endpoint.endpointId, enabled: true, preferred_source: "matter",
          });
        }
      });
    } catch (error) {
      this.#lastError = "Commission persistence requires operator repair";
      throw error;
    }
    return endpoints;
  }

  async #threadDatasetCleanupPending(): Promise<boolean> {
    try {
      await access(join(this.settings.storageDir, THREAD_DATASET_PENDING_MARKER));
      return true;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
      throw error;
    }
  }

  async #clearThreadDatasetPending(): Promise<void> {
    try {
      await unlink(join(this.settings.storageDir, THREAD_DATASET_PENDING_MARKER));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
}

export { EventCursorExpiredError };

function publicNodeSnapshot(node: Awaited<ReturnType<MatterBackend["listNodes"]>>[number]): JsonObject {
  const attributes = Object.fromEntries(
    Object.entries(node.attributes).filter(([path]) => isPublicAttributePath(path)),
  );
  return {
    node_id: node.nodeId,
    available: node.available,
    date_commissioned: node.dateCommissioned ?? null,
    matter_version: node.matterVersion ?? null,
    attributes,
  };
}

function isPublicAttributePath(path: string): boolean {
  const [endpointId, clusterId, attributeId] = path.split("/").map(Number);
  if (endpointId === 0 && clusterId === 40) {
    // Public Basic Information identity and version fields only. Location, serial number,
    // unique ID, capability minima, and product URLs remain private.
    return [1, 2, 3, 4, 5, 7, 8, 9, 10].includes(attributeId ?? -1);
  }
  if (endpointId === undefined || endpointId < 1 || clusterId === undefined || attributeId === undefined) return false;
  return new Set([
    "29/0", "29/1", "29/2", "29/3",
    "6/0", "8/0", "47/12", "69/0",
    "1024/0", "1026/0", "1029/0", "1030/0",
  ]).has(`${clusterId}/${attributeId}`);
}

function keyFor(nodeId: string, endpointId: number): string {
  return `${nodeId}:${endpointId}`;
}

function deviceClass(capabilities: string[]): string {
  if (capabilities.includes("switch_on")) return "switch";
  if (capabilities.includes("temperature_c") || capabilities.includes("humidity_percent")) return "sensor";
  if (capabilities.includes("contact_open")) return "binary_sensor";
  return "matter_device";
}

function safeMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? "unknown error");
}

function validSsid(ssid: string): boolean {
  const bytes = Buffer.byteLength(ssid, "utf8");
  return ssid.trim() === ssid && bytes >= 1 && bytes <= 32;
}

function statusError(statusCode: number, message: string): Error & { statusCode: number } {
  return Object.assign(new Error(message), { statusCode });
}
