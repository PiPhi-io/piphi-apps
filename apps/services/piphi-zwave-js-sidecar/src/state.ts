import {
  AutomationRegistry,
  FileAutomationIdempotencyStore,
  bootstrapRuntimeAuthFromEnv,
  buildLocalEventRecord,
  createRuntimeStarter,
  scheduleEventDelivery,
  shutdownBackgroundTasks,
  type RuntimeRegistry,
} from "piphi-runtime-kit-node";
import { createHash, randomUUID } from "node:crypto";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";

import { parentToken } from "./authorization.js";
import { commands } from "./contract.js";
import { CommissioningInputError, createZWaveJsDriverSession } from "./driver-session.js";
import { integrationId, integrationName, integrationVersion, requireStateDirectory, stateDirectory } from "./settings.js";
import { BoundedEventBuffer, sanitizeZWaveValue, SerialCommandQueue } from "./transport.js";
import { writeOnce, writeResult } from "./write-intent.js";
import type {
  DeviceConfig,
  DeviceEntry,
  DeviceState,
  DriverCommand,
  DriverSession,
  DriverSessionFactory,
  ZWaveNetworkSnapshot,
  ZWaveTransportEvent,
  ZWaveValueId,
} from "./types.js";

export const starter = createRuntimeStarter({
  integrationId,
  integrationName,
  version: integrationVersion,
  maxRecentEvents: 250,
});

export const runtime = starter.runtime;
bootstrapRuntimeAuthFromEnv(runtime);
export const registry = starter.registry as unknown as RuntimeRegistry<
  DeviceState,
  DeviceEntry,
  Record<string, unknown>
>;
export const telemetry = starter.telemetryClient;
export const configSync = starter.configSync;
export const automations = new AutomationRegistry(stateDirectory ? {
  idempotencyStore: new FileAutomationIdempotencyStore(join(stateDirectory, "automation-actions")),
} : {});

let sessionFactory: DriverSessionFactory = createZWaveJsDriverSession;
let activeSession: DriverSession | undefined;
let activeConfigId: string | undefined;
let eventBuffer = new BoundedEventBuffer();
let commandQueue = new SerialCommandQueue();
let exclusive = false;
type Mode = "inclusion" | "exclusion" | "replacement";
type Administration = {
  mode: Mode;
  session: DriverSession;
  generation: number;
  identity: string;
  phase: "starting" | "active" | "uncertain";
  startPending: boolean;
  terminal: boolean;
  stopping: boolean;
  lateStopQueued: boolean;
  unwatch?: () => void;
  interrupt: () => void;
  timer: NodeJS.Timeout;
  expired: boolean;
};
let administration: Administration | undefined;

const persistedConfigPath = () => join(requireStateDirectory(), "controller-config.json");

export function setDriverSessionFactory(factory: DriverSessionFactory): void {
  if (activeSession) throw new Error("cannot replace driver factory while a controller is active");
  sessionFactory = factory;
}

export function resetDriverSessionFactory(): void {
  setDriverSessionFactory(createZWaveJsDriverSession);
}

export function buildEntry(config: DeviceConfig): DeviceEntry {
  const configId = String(config.configId ?? config.id);
  return {
    configId,
    deviceId: String(config.deviceId ?? config.id),
    containerId: config.containerId,
    integrationId: config.integrationId ?? integrationId,
    controllerPath: config.controller_path,
    alias: config.alias,
    config,
  };
}

export async function applyConfig(config: DeviceConfig): Promise<void> {
  return withExclusive(() => replaceController(config));
}

async function replaceController(config: DeviceConfig): Promise<void> {
  validateConfig(config);
  requireStateDirectory();
  const entry = buildEntry(config);
  if (activeConfigId && activeConfigId !== entry.configId) {
    throw new Error("only_one_controller_configuration_is_supported");
  }

  const nextEventBuffer = new BoundedEventBuffer(config.event_queue_capacity ?? 1_000);
  const nextCommandQueue = new SerialCommandQueue(config.command_queue_capacity ?? 100);
  const session = sessionFactory({
    config,
    onEvent: (event) => {
      if (eventBuffer === nextEventBuffer && activeConfigId === entry.configId) receiveZWaveEvent(entry, event);
    },
  });
  const previousSession = activeSession;
  const previousConfigId = activeConfigId;
  const previousEntry = previousConfigId ? registry.get(previousConfigId) : undefined;
  const previousEventBuffer = eventBuffer;
  const previousCommandQueue = commandQueue;
  if (previousSession) await previousSession.stop();

  eventBuffer = nextEventBuffer;
  commandQueue = nextCommandQueue;
  activeSession = session;
  activeConfigId = entry.configId;
  registry.set(entry.configId, entry);
  updateControllerState(entry);

  try {
    await session.start();
    const candidate = session.snapshot();
    if (candidate.lifecycle !== "ready" || !candidate.networkIdentityHash || !candidate.controllerIdentityHash) {
      throw new Error("controller_identity_not_ready");
    }
    await persistConfig(config);
  } catch (error) {
    await session.stop();
    if (previousSession && previousEntry) {
      eventBuffer = previousEventBuffer;
      commandQueue = previousCommandQueue;
      activeSession = previousSession;
      activeConfigId = previousConfigId;
      registry.set(previousEntry.configId, previousEntry);
      try {
        await previousSession.start();
      } catch {
        // Preserve the previous identity and degraded state for explicit recovery.
      }
      updateControllerState(previousEntry);
    } else {
      eventBuffer = previousEventBuffer;
      commandQueue = previousCommandQueue;
      activeSession = undefined;
      activeConfigId = undefined;
      registry.remove(entry.configId);
    }
    throw error;
  }

  updateControllerState(entry);
  appendRuntimeEvent("runtime.config.applied", entry, {
    controller_path_suffix: session.snapshot().controllerPathSuffix,
    alias: config.alias ?? null,
  });
}

export async function removeConfig(configId: string): Promise<boolean> {
  return withExclusive(() => detachController(configId));
}

async function detachController(configId: string): Promise<boolean> {
  const entry = registry.get(configId);
  if (!entry) return false;
  await rm(persistedConfigPath(), { force: true });
  if (activeConfigId === configId && activeSession) await activeSession.stop();
  activeSession = undefined;
  activeConfigId = undefined;
  registry.remove(configId);
  appendRuntimeEvent("runtime.config.removed", entry, {
    controller_path_suffix: controllerPathSuffix(entry.controllerPath),
    alias: entry.alias ?? null,
  });
  return true;
}

export async function restorePersistedConfig(): Promise<boolean> {
  if (!parentToken() || !stateDirectory) return false;
  if (activeSession) return true;
  let saved: string;
  try {
    saved = await readFile(persistedConfigPath(), "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
  await applyConfig(JSON.parse(saved) as DeviceConfig);
  return true;
}

export async function beginCommissioning(options: { dsk: string; security_classes: string[]; timeout_seconds: number }) {
  return startAdministration("inclusion", options.timeout_seconds, (session) =>
    session.beginInclusion({ dsk: options.dsk, securityClasses: options.security_classes }));
}

export async function cancelCommissioning() {
  return stopAdministration("inclusion");
}

export async function beginExclusion(timeoutSeconds: number) {
  return startAdministration("exclusion", timeoutSeconds, (session) => session.beginExclusion());
}

export async function cancelExclusion() {
  return stopAdministration("exclusion");
}

export async function reconcileFailedNode(operation: "remove" | "replace", nodeId: number, options?: { dsk: string; security_classes: string[]; timeout_seconds: number }) {
  if (operation === "remove") {
    await withAdministration((session) => session.removeFailedNode(nodeId));
    return { accepted: true, operation, node_id: nodeId };
  }
  if (!options) throw new Error("replacement_not_started");
  await startAdministration("replacement", options.timeout_seconds, (session) =>
    session.replaceFailedNode(nodeId, { dsk: options.dsk, securityClasses: options.security_classes }));
  return { accepted: true, operation, node_id: nodeId, stop_attempt_after_seconds: options.timeout_seconds };
}

export async function createNVMBackup() {
  return withAdministration(async (session, generation) => {
    const identity = requireControllerIdentity(session);
    const data = await session.backupNVM();
    if (!data.byteLength || session.snapshot().reconnectCount !== generation ||
        requireControllerIdentity(session) !== identity) throw new Error("backup_unconfirmed");
    const id = `${new Date().toISOString().replace(/[:.]/g, "-")}-${randomUUID()}`;
    const digest = createHash("sha256").update(data).digest("hex");
    const directory = join(requireStateDirectory(), "nvm-backups");
    await mkdir(directory, { recursive: true, mode: 0o700 });
    await atomicWrite(join(directory, `${id}.bin`), data);
    await atomicWrite(join(directory, `${id}.json`), Buffer.from(`${JSON.stringify({ id, digest, size: data.byteLength, controller_identity_hash: identity, created_at: new Date().toISOString() })}\n`));
    return { id, digest, size: data.byteLength, controller_identity_hash: identity };
  });
}

export async function executeDriverCommand(
  configId: string,
  commandName: keyof typeof commands | "set_value",
  args: Record<string, unknown>,
  write?: { key: string; deviceId: string },
): Promise<Record<string, unknown>> {
  if (exclusive || currentAdministration()) busy();
  const entry = registry.get(configId);
  const session = activeSession;
  if (!entry || activeConfigId !== configId || !session) throw new Error("controller_not_configured");
  const command = parseDriverCommand(commandName, args);
  const initial = session.snapshot();
  const checkSession = (after = false) => {
    const current = session.snapshot();
    if (session !== activeSession || activeConfigId !== configId ||
        current.networkIdentityHash !== initial.networkIdentityHash ||
        current.controllerIdentityHash !== initial.controllerIdentityHash ||
        (!(after && command.name === "reconnect_driver") && current.reconnectCount !== initial.reconnectCount) ||
        (command.name !== "reconnect_driver" && current.lifecycle !== "ready")) {
      throw Object.assign(new Error("controller_session_changed"), { statusCode: 409 });
    }
  };
  if (command.name === "set_value" && (!write?.key || !initial.networkIdentityHash || !initial.controllerIdentityHash)) {
    throw Object.assign(new Error("write_authority_missing"), { statusCode: 400 });
  }
  let expired = false;
  const operation = commandQueue.submit(async () => {
    checkSession();
    const execute = async () => {
      checkSession();
      if (expired) throw new Error("write_timeout");
      const result = await session.execute(command);
      if (expired) throw new Error("write_timeout");
      checkSession(true);
      return result;
    };
    let result: Record<string, unknown>;
    if (command.name === "set_value" && write) {
      const receipt = await writeOnce(write.key, {
        configId, deviceId: write.deviceId, controller: initial.controllerIdentityHash,
        network: initial.networkIdentityHash, command,
      }, async () => { await execute(); }).catch(() => writeResult("unknown"));
      result = receipt.ok ? {
        ...receipt, node_id: command.nodeId, value_id: command.valueId,
        accepted_value: sanitizeZWaveValue(command.value),
      } : receipt;
    } else {
      result = await execute();
    }
    if (expired || result.replayed || result.ok === false) return result;
    checkSession(true);
    updateControllerState(entry);
    appendRuntimeEvent("runtime.command.completed", entry, {
      command: commandName,
      node_id: "nodeId" in command ? command.nodeId : null,
    });
    return result;
  });
  if (command.name !== "set_value") return operation;
  // The parent waits 10s. Keep the serial queue occupied until the real
  // operation settles, even when the HTTP caller has already received unknown.
  let timer: NodeJS.Timeout | undefined;
  const deadline = new Promise<ReturnType<typeof writeResult>>((resolve) => {
    timer = setTimeout(() => { expired = true; resolve(writeResult("unknown")); }, 8_000);
  });
  try { return await Promise.race([operation, deadline]); } finally { clearTimeout(timer); }
}

export function readZWaveEvents(after = 0, limit = 100) {
  return eventBuffer.read(after, limit);
}

export function zwaveNetworkSnapshot(): ZWaveNetworkSnapshot {
  const entry = activeConfigId ? registry.get(activeConfigId) : undefined;
  if (!entry || !activeSession) throw new Error("controller_not_configured");
  return {
    schema_version: "piphi.zwave.snapshot.v1",
    generated_at: new Date().toISOString(),
    config_id: entry.configId,
    stream_id: eventBuffer.streamId,
    latest_sequence: eventBuffer.lastSequence,
    dropped_event_count: eventBuffer.dropped,
    controller: activeSession.snapshot(),
    nodes: activeSession.nodesSnapshot(),
  };
}

export function controllerDiagnostics(): Record<string, unknown> {
  const owner = currentAdministration();
  return {
    administration: owner ? {
      mode: owner.mode, phase: owner.phase, expired: owner.expired,
      start_pending: owner.startPending, stop_pending: owner.stopping,
      ...(owner.phase === "uncertain" ? { recovery: "manual_controller_verification_required" } : {}),
    } : null,
    snapshot: activeSession?.snapshot() ?? null,
    event_queue: {
      depth: eventBuffer.depth,
      capacity: eventBuffer.capacity,
      dropped: eventBuffer.dropped,
      latest_sequence: eventBuffer.lastSequence,
    },
    command_queue: {
      depth: commandQueue.depth,
      capacity: commandQueue.capacity,
    },
  };
}

export async function shutdownRuntime(): Promise<void> {
  if (administration) retireAdministration(administration);
  const session = activeSession;
  activeSession = undefined;
  activeConfigId = undefined;
  if (session) await session.stop();
  await shutdownBackgroundTasks(runtime.processState, { gracePeriodMs: 3_000 });
}

export function appendRuntimeEvent(
  eventType: string,
  entry: Partial<DeviceEntry> & { deviceId: string; configId: string },
  payload: Record<string, unknown>,
) {
  return registry.appendEvent(
    buildLocalEventRecord({
      eventType,
      deviceId: entry.deviceId,
      configId: entry.configId,
      containerId: entry.containerId ?? runtime.auth.containerId ?? null,
      integrationId: entry.integrationId ?? integrationId,
      source: integrationId,
      severity: "info",
      payload,
    }),
  );
}

function receiveZWaveEvent(
  entry: DeviceEntry,
  event: Omit<ZWaveTransportEvent, "sequence">,
): void {
  if (event.event_type === "driver.ready") currentAdministration();
  const buffered = eventBuffer.append(event);
  appendRuntimeEvent("zwave.transport.event", entry, { event: buffered });
  updateControllerState(entry);
  if (runtime.auth.containerId && runtime.auth.internalToken) {
    void scheduleEventDelivery({
      processState: runtime.processState,
      eventClient: starter.eventClient,
      authContext: runtime.auth,
      eventType: "zwave.transport.event",
      device: entry,
      payload: { event: buffered },
      source: integrationId,
      ts: event.occurred_at,
    }).catch(() => undefined);
  }
}

function updateControllerState(entry: DeviceEntry): void {
  const snapshot = activeSession?.snapshot();
  const state: DeviceState = {
    connected: snapshot?.lifecycle === "ready",
    driver_ready: snapshot?.driverReady ?? false,
    controller_ready: snapshot?.controllerReady ?? false,
    controller_path_suffix: snapshot?.controllerPathSuffix ?? controllerPathSuffix(entry.controllerPath),
    lifecycle: snapshot?.lifecycle ?? "stopped",
    node_count: snapshot?.nodeCount ?? 0,
    ready_node_count: snapshot?.readyNodeCount ?? 0,
    sleeping_node_count: snapshot?.sleepingNodeCount ?? 0,
    dead_node_count: snapshot?.deadNodeCount ?? 0,
    event_sequence: eventBuffer.lastSequence,
    event_queue_depth: eventBuffer.depth,
    dropped_event_count: eventBuffer.dropped,
    command_queue_depth: commandQueue.depth,
    command_queue_capacity: commandQueue.capacity,
    last_event_at: snapshot?.lastEventAt ?? null,
    last_error_code: snapshot?.lastErrorCode ?? null,
    alias: entry.alias,
  };
  registry.updateState(entry.configId, state, entry.deviceId);
}

function invalidId(): never {
  throw Object.assign(new Error("invalid_or_conflicting_id"), { statusCode: 400 });
}

function alias(input: Record<string, unknown>, name: string, alternate: string) {
  if (name in input && alternate in input && input[name] !== input[alternate]) invalidId();
  return name in input ? input[name] : input[alternate];
}

function integerId(value: unknown, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) invalidId();
  return value;
}

export function commandNodeId(args: Record<string, unknown>): number {
  if (!args || typeof args !== "object" || Array.isArray(args)) invalidId();
  return integerId(alias(args, "node_id", "nodeId"), 1, 4_000);
}

function parseDriverCommand(commandName: keyof typeof commands | "set_value", args: Record<string, unknown>): DriverCommand {
  if (commandName === "refresh_controller_information") return { name: commandName };
  if (commandName === "reconnect_driver") return { name: commandName };
  const nodeId = commandNodeId(args);
  if (commandName === "set_value") {
    if (Object.keys(args).some((key) => !["node_id", "value_id", "value"].includes(key))) invalidId();
    const valueId = parseValueId(args.value_id);
    if (!["boolean", "number", "string"].includes(typeof args.value) ||
        (typeof args.value === "number" && !Number.isFinite(args.value))) throw new Error("value is required");
    return {
      name: commandName,
      nodeId,
      valueId,
      value: args.value,
    };
  }
  return { name: commandName, nodeId } as DriverCommand;
}

function parseValueId(raw: unknown): ZWaveValueId {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) invalidId();
  const input = raw as Record<string, unknown>;
  if (Object.keys(input).some((key) => !["command_class", "endpoint", "property", "property_key"].includes(key))) invalidId();
  const commandClass = integerId(input.command_class, 0, 0xffff);
  const endpoint = integerId("endpoint" in input ? input.endpoint : 0, 0, 127);
  const property = input.property;
  if (typeof property !== "string" && typeof property !== "number") invalidId();
  const propertyKey = input.property_key;
  if (propertyKey != null && typeof propertyKey !== "string" && typeof propertyKey !== "number") invalidId();
  return {
    command_class: commandClass,
    endpoint,
    property,
    ...(propertyKey != null ? { property_key: propertyKey } : {}),
  };
}

function validateConfig(config: DeviceConfig): void {
  if (!config || typeof config !== "object") throw new Error("configuration is required");
  if (typeof config.id !== "string" || !config.id.trim() ||
      [config.configId, config.deviceId].some((id) => id != null && typeof id !== "string")) throw new Error("id is required");
  if (!String(config.controller_path ?? "").trim()) throw new Error("controller_path is required");
}

function controllerPathSuffix(path: string): string {
  const name = path.split("/").filter(Boolean).at(-1) ?? "unknown";
  return name.length > 12 ? name.slice(-12) : name;
}

async function persistConfig(config: DeviceConfig): Promise<void> {
  await mkdir(requireStateDirectory(), { recursive: true, mode: 0o700 });
  await atomicWrite(persistedConfigPath(), Buffer.from(`${JSON.stringify(config)}\n`));
}

async function atomicWrite(path: string, data: Uint8Array): Promise<void> {
  const temporary = `${path}.${process.pid}.tmp`;
  await writeFile(temporary, data, { mode: 0o600 });
  await rename(temporary, path);
}

function busy(): never {
  throw Object.assign(new Error("controller_administration_busy"), { statusCode: 409 });
}

async function withExclusive<T>(operation: () => Promise<T>): Promise<T> {
  if (exclusive || commandQueue.depth || currentAdministration()) busy();
  exclusive = true;
  try { return await operation(); } finally { exclusive = false; }
}

async function withAdministration<T>(operation: (session: DriverSession, generation: number) => Promise<T>): Promise<T> {
  return withExclusive(async () => {
    if (!activeSession || !activeConfigId) throw new Error("controller_not_configured");
    const session = activeSession;
    const initial = session.snapshot();
    if (initial.lifecycle !== "ready" || !initial.controllerIdentityHash) throw new Error("controller_identity_not_ready");
    const result = await operation(session, initial.reconnectCount);
    const current = session.snapshot();
    if (session !== activeSession || current.lifecycle !== "ready" ||
        initial.controllerIdentityHash !== current.controllerIdentityHash || initial.reconnectCount !== current.reconnectCount) {
      throw Object.assign(new Error("administration_outcome_unknown"), { statusCode: 409 });
    }
    return result;
  });
}

function retireAdministration(owner: Administration): void {
  if (administration !== owner) return;
  administration = undefined;
  clearTimeout(owner.timer);
  owner.interrupt();
  owner.unwatch?.();
}

function currentAdministration(): Administration | undefined {
  const owner = administration;
  if (!owner) return;
  const snapshot = owner.session.snapshot();
  if (owner.session !== activeSession || snapshot.reconnectCount !== owner.generation) {
    retireAdministration(owner);
    return;
  }
  return owner;
}

function ownsReadyController(owner: Administration): boolean {
  if (currentAdministration() !== owner) return false;
  const snapshot = owner.session.snapshot();
  return snapshot.lifecycle === "ready" && snapshot.controllerIdentityHash === owner.identity;
}

async function startAdministration(mode: Mode, seconds: number, start: (session: DriverSession) => Promise<boolean>) {
  if (exclusive || commandQueue.depth || currentAdministration()) busy();
  const session = activeSession;
  if (!session || !activeConfigId) throw new Error("controller_not_configured");
  const snapshot = session.snapshot();
  if (snapshot.lifecycle !== "ready" || !snapshot.controllerIdentityHash) throw new Error("controller_identity_not_ready");
  const kind = mode === "exclusion" ? "exclusion" : "inclusion";
  let interrupt!: () => void;
  const interrupted = new Promise<void>((resolve) => { interrupt = resolve; });
  const owner: Administration = {
    session, mode, generation: snapshot.reconnectCount, identity: snapshot.controllerIdentityHash,
    phase: "starting", startPending: true, terminal: false, stopping: false,
    lateStopQueued: false, expired: false, interrupt,
    timer: setTimeout(() => {
      if (currentAdministration() !== owner) return;
      owner.expired = true;
      owner.phase = "uncertain";
      owner.interrupt();
      void stopAdministration(kind, owner).catch(() => undefined);
    }, seconds * 1_000),
  };
  administration = owner;
  owner.timer.unref();
  const unknown = Object.assign(new Error("administration_outcome_unknown"), { statusCode: 409 });
  try {
    owner.unwatch = session.watchAdministration?.(kind, () => {
      if (!ownsReadyController(owner)) return;
      owner.terminal = true;
      // A terminal event does not cancel an outstanding driver call.
      if (!owner.stopping) retireAdministration(owner);
    });
  } catch (error) {
    retireAdministration(owner);
    throw error;
  }
  if (!ownsReadyController(owner)) throw unknown;
  let started: boolean | void;
  const invoke = async () => {
    let accepted: boolean;
    try { accepted = await start(session); } finally { owner.startPending = false; }
    // The deadline may already have returned unknown to the caller. A stop
    // issued before acceptance cannot prove the late operation was stopped.
    if (accepted && owner.expired && ownsReadyController(owner)) {
      if (owner.stopping) owner.lateStopQueued = true;
      else void stopAdministration(kind, owner).catch(() => undefined);
    }
    return accepted;
  };
  try {
    started = await Promise.race([invoke(), interrupted]);
  } catch (error) {
    // Only adapter validation, before calling the controller, proves no start.
    if (error instanceof CommissioningInputError) {
      retireAdministration(owner);
      throw error;
    }
    owner.phase = "uncertain";
    throw unknown;
  }
  if (!ownsReadyController(owner) || owner.expired || typeof started !== "boolean") {
    owner.phase = "uncertain";
    throw unknown;
  }
  if (!started) {
    retireAdministration(owner);
    throw Object.assign(new Error(`${mode}_not_started`), { statusCode: 409 });
  }
  owner.phase = "active";
  return { started: true, stop_attempt_after_seconds: seconds };
}

async function stopAdministration(kind: "inclusion" | "exclusion", expected?: Administration) {
  const owner = currentAdministration();
  if (!owner || (expected && owner !== expected) || owner.stopping || (owner.mode === "exclusion") !== (kind === "exclusion")) busy();
  const unconfirmed = Object.assign(new Error("administration_stop_unconfirmed"), { statusCode: 409 });
  if (!ownsReadyController(owner)) throw unconfirmed;
  owner.stopping = true;
  const beforeStart = owner.startPending;
  const stop = async () => {
    try {
      const stopped = await (kind === "exclusion" ? owner.session.stopExclusion() : owner.session.stopInclusion());
      if (!stopped || beforeStart || !ownsReadyController(owner)) return false;
      retireAdministration(owner);
      return true;
    } finally {
      owner.stopping = false;
      if (owner.terminal) {
        retireAdministration(owner);
      } else if (owner.lateStopQueued) {
        owner.lateStopQueued = false;
        void stopAdministration(kind, owner).catch(() => undefined);
      }
    }
  };
  let timer: NodeJS.Timeout | undefined;
  const deadline = new Promise<false>((resolve) => { timer = setTimeout(() => resolve(false), 5_000); });
  try {
    const stopped = await Promise.race([stop().catch(() => false), deadline]);
    if ((!stopped && (!owner.terminal || owner.stopping)) || owner.session !== activeSession || owner.session.snapshot().reconnectCount !== owner.generation) {
      owner.phase = "uncertain";
      throw unconfirmed;
    }
    return { stopped: true };
  } finally { clearTimeout(timer); }
}

function requireControllerIdentity(session: DriverSession): string {
  const identity = session.snapshot().controllerIdentityHash;
  if (!identity) throw new Error("controller_identity_not_ready");
  return identity;
}

for (const commandName of Object.keys(commands) as Array<keyof typeof commands>) {
  automations.action(commandName, {
    label: commands[commandName].description,
  })(async (request) => {
    const target = request.target && typeof request.target === "object"
      ? request.target as Record<string, unknown>
      : {};
    const deviceId = String(request.deviceId ?? target.device_id ?? "zwave-js-service");
    const configId = String(request.configId ?? target.config_id ?? deviceId);
    const result = await executeDriverCommand(configId, commandName, request.args ?? {});
    return { command: commandName, device_id: deviceId, config_id: configId, ...result };
  });
}
