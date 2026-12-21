import crypto from "node:crypto";
import type { EventEmitter } from "node:events";
import { ReadlineParser, SerialPort } from "serialport";

import { logger } from "../server.js";
import { emit_event, handle_runtime_error, send_telemetry, sign_payload } from "./common.js";
import {
  applyParsedSentenceToFixState,
  buildUnits,
  createInitialFixState,
  createMergedFixSnapshot,
  processNmeaSentence,
  type FixMetrics,
  type FixState,
  type MergedFixSnapshot,
} from "./gps-fix.js";
import {
  type FixDetails,
  getActiveConfigs,
  getRuntimeSnapshot,
  removeActiveConfig,
  requireHardwareMode,
  requireSerialInput,
  setRuntimeStatus,
  updateDeviceRuntime,
  upsertActiveConfig,
  validSerialInput,
} from "./runtime.js";
import { persistConfigs } from "./persistence.js";

const LIKELY_SERIAL_PATH_PATTERN =
  /(tty(USB|ACM|AMA)\d+|rfcomm\d+|cu\.(usb|SLAB_USB|usbserial|wchusbserial)|tty\.usb)/i;
const EXACT_GPS_DEVICE_MATCHES: Record<string, string> = {
  "1546:01a7": "VK162 USB GPS",
  "1546:01a8": "VK172 USB GPS",
};
const GPS_VENDOR_HINTS = [
  "gps",
  "gnss",
  "u-blox",
  "ublox",
  "globalsat",
  "vk162",
  "vk172",
  "bu-353",
  "navigation",
];
const SERIAL_BRIDGE_HINTS: Record<string, string> = {
  "067b:2303": "Prolific USB-serial adapter",
  "10c4:ea60": "Silicon Labs CP210x adapter",
  "0403:6001": "FTDI USB-serial adapter",
  "1a86:7523": "WCH CH340 adapter",
};

interface GPSDiscoveryDevice extends Record<string, unknown> {
  id: string;
  path: string;
  receiver_id?: string;
  name: string;
  manufacturer: string | null;
  product: string | null;
  vendorId: string | null;
  productId: string | null;
  serialNumber: string | null;
  locationId: string | null;
  hwid: string;
  confidence: string;
  score: number;
  likely_gps: boolean;
  detected_as: string | null;
  driver_family: string | null;
  detection_reasons: string[];
}

export interface SerialConnection extends EventEmitter {
  isOpen: boolean;
  open(callback: (error: Error | null) => void): void;
  close(callback: (error: Error | null) => void): void;
  pipe(destination: ReadlineParser): ReadlineParser;
  unpipe?(destination: ReadlineParser): unknown;
}

type ListedPort = Awaited<ReturnType<typeof SerialPort.list>>[number];

interface GPSConfig {
  id?: string;
  config_id?: string;
  device_id?: string;
  integration_id?: string;
  path: string;
  receiver_id?: string;
  container_id?: string | null;
  configName?: string;
  secret?: string;
}

interface GPSContext {
  configId: string;
  deviceId: string;
  receiverId: string;
  containerId: string | null;
  integrationId: string | null;
  configName: string;
  signature: string | null;
}

interface GPSRefreshResult {
  success: boolean;
  message?: string;
  path?: string;
  is_open?: boolean;
}

interface GPSTestHooks {
  getGPSDevicePaths?: () => Promise<GPSDiscoveryDevice[]>;
  createSerialConnection?: (path: string) => SerialConnection;
}

let gpsTestHooks: GPSTestHooks | null = null;

function safeString(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function sanitizeVidPid(value: unknown): string {
  return safeString(value).trim().toLowerCase();
}

function getVidPid(port: ListedPort): string | null {
  const vendorId = sanitizeVidPid(port.vendorId);
  const productId = sanitizeVidPid(port.productId);
  if (!vendorId || !productId) {
    return null;
  }
  return `${vendorId}:${productId}`;
}

function getHwidString(port: ListedPort): string {
  let hwid = `USB VID:PID=${port.vendorId ?? "????"}:${port.productId ?? "????"}`;
  if (port.serialNumber) hwid += ` SER=${port.serialNumber}`;
  if (port.locationId) hwid += ` LOCATION=${port.locationId}`;
  return hwid;
}

function stableReceiverId(port: ListedPort): string {
  const identity = [
    sanitizeVidPid(port.vendorId),
    sanitizeVidPid(port.productId),
    safeString(port.serialNumber).trim(),
    safeString(port.locationId).trim(),
  ].filter(Boolean);
  const source = identity.length >= 3 ? identity.join(":") : safeString(port.path);
  return `gps-${crypto.createHash("sha256").update(source).digest("hex").slice(0, 20)}`;
}

function classifyDeviceConfidence(score: number): string {
  if (score >= 100) return "confirmed";
  if (score >= 50) return "likely";
  if (score >= 10) return "possible";
  return "unknown";
}

export function scoreGPSPort(port: ListedPort): GPSDiscoveryDevice {
  const path = safeString(port.path);
  const manufacturer = safeString(port.manufacturer);
  const product = safeString((port as ListedPort & { product?: unknown }).product);
  const serialNumber = safeString(port.serialNumber);
  const locationId = safeString(port.locationId);
  const vidPid = getVidPid(port);
  const haystack = [path, manufacturer, product, serialNumber, locationId, getHwidString(port)]
    .join(" ")
    .toLowerCase();
  const reasons: string[] = [];
  let score = 0;
  let detectedAs: string | null = null;

  if (vidPid && EXACT_GPS_DEVICE_MATCHES[vidPid]) {
    score += 100;
    detectedAs = EXACT_GPS_DEVICE_MATCHES[vidPid];
    reasons.push(`known_gps_vid_pid:${vidPid}`);
  }

  if (vidPid && SERIAL_BRIDGE_HINTS[vidPid]) {
    score += 15;
    reasons.push(`usb_serial_bridge:${SERIAL_BRIDGE_HINTS[vidPid]}`);
  }

  if (vidPid && vidPid.startsWith("1546:")) {
    score += 25;
    reasons.push("ublox_vendor_family");
  }

  const matchedHints = GPS_VENDOR_HINTS.filter((hint) => haystack.includes(hint));
  if (matchedHints.length > 0) {
    score += 50;
    reasons.push(`gps_keywords:${matchedHints.join(",")}`);
    if (!detectedAs) {
      detectedAs = matchedHints[0] ?? null;
    }
  }

  if (LIKELY_SERIAL_PATH_PATTERN.test(path)) {
    score += 10;
    reasons.push("serial_path_pattern");
  }

  const confidence = classifyDeviceConfidence(score);
  const likelyGps = confidence !== "unknown";
  const driverFamily = vidPid && SERIAL_BRIDGE_HINTS[vidPid] ? SERIAL_BRIDGE_HINTS[vidPid] : null;
  const displayName = detectedAs
    ? `${path} (${detectedAs})`
    : product || manufacturer
      ? `${path} (${product || manufacturer})`
      : path;

  return {
    id: stableReceiverId(port),
    path,
    name: displayName,
    manufacturer: manufacturer || null,
    product: product || null,
    vendorId: sanitizeVidPid(port.vendorId) || null,
    productId: sanitizeVidPid(port.productId) || null,
    serialNumber: serialNumber || null,
    locationId: locationId || null,
    hwid: getHwidString(port),
    confidence,
    score,
    likely_gps: likelyGps,
    detected_as: detectedAs,
    driver_family: driverFamily,
    detection_reasons: reasons,
  };
}

function createSerialConnection(path: string): SerialConnection {
  requireSerialInput({ path });
  if (gpsTestHooks?.createSerialConnection) return gpsTestHooks.createSerialConnection(path);
  return new SerialPort({ path, baudRate: 57600, autoOpen: false }) as SerialConnection;
}

async function listCandidateGPSDevices(): Promise<GPSDiscoveryDevice[]> {
  const ports = await SerialPort.list();
  return ports
    .map(scoreGPSPort)
    .filter((port) => validSerialInput(port, true) && (port.score >= 10 || LIKELY_SERIAL_PATH_PATTERN.test(port.path)))
    .sort((left, right) => right.score - left.score || left.path.localeCompare(right.path));
}

async function getGPSDeviceInfo(path: string): Promise<GPSDiscoveryDevice | null> {
  const devices = await getGPSDevicePaths();
  return devices.find((device) => device.path === path) || null;
}

export async function initializeClient(serialPort: string): Promise<GPS> {
  requireSerialInput({ path: serialPort });
  const existingClient = GPS.gpsSerialPortMap[serialPort];
  if (existingClient) {
    return existingClient;
  }
  return new GPS(serialPort);
}

export async function getGPSerialPort(serialPort: string): Promise<GPS | undefined> {
  return GPS.gpsSerialPortMap[serialPort];
}

export async function getGPSDevicePaths(): Promise<GPSDiscoveryDevice[]> {
  requireHardwareMode();
  if (gpsTestHooks?.getGPSDevicePaths) {
    return gpsTestHooks.getGPSDevicePaths();
  }
  return listCandidateGPSDevices();
}

export function getEntitiesPayload(): { entities: Array<Record<string, unknown>> } {
  const activeConfigs = getActiveConfigs();
  const entities = activeConfigs.flatMap((config) => [
    { id: `${config.deviceId}.latitude`, device_id: config.deviceId, name: `${config.configName} Latitude`, capabilities: ["latitude"] },
    { id: `${config.deviceId}.longitude`, device_id: config.deviceId, name: `${config.configName} Longitude`, capabilities: ["longitude"] },
    { id: `${config.deviceId}.satellites`, device_id: config.deviceId, name: `${config.configName} Satellites`, capabilities: ["satellites"] },
    { id: `${config.deviceId}.speed_knots`, device_id: config.deviceId, name: `${config.configName} Speed`, capabilities: ["speed_knots"] },
    { id: `${config.deviceId}.fix_status`, device_id: config.deviceId, name: `${config.configName} Fix Status`, capabilities: ["fix_status"] },
    { id: `${config.deviceId}.fix_quality`, device_id: config.deviceId, name: `${config.configName} Fix Quality`, capabilities: ["fix_quality"] },
    { id: `${config.deviceId}.hdop`, device_id: config.deviceId, name: `${config.configName} HDOP`, capabilities: ["hdop"] },
  ]);
  return { entities };
}

export function getStatePayload(): Record<string, unknown> {
  const snapshot = getRuntimeSnapshot() as {
    status: string;
    devices: Record<string, unknown>;
    activeConfigs: Record<string, unknown>;
    telemetry: Record<string, unknown>;
  };
  return {
    status: snapshot.status,
    devices: snapshot.devices,
    active_configs: Object.values(snapshot.activeConfigs),
    telemetry: snapshot.telemetry,
  };
}

export function getDiagnosticsPayload(): Record<string, unknown> {
  return getRuntimeSnapshot();
}

// The serial map, runtime registry and shared snapshot must change in the same order.
let lifecycle = Promise.resolve();
function serializeLifecycle<T>(operation: () => Promise<T>): Promise<T> {
  const result = lifecycle.then(operation);
  lifecycle = result.then(() => {}, () => {});
  return result;
}

export async function configureGPSDevice(
  config: Record<string, unknown>,
  options: { persist?: boolean } = {},
): Promise<Record<string, unknown>> {
  const { ready } = await serializeLifecycle(async () => {
    requireSerialInput(config);
    const path = config.path as string;
    const { configId, receiver, device } = gpsIdentity(config);
    const active = getActiveConfigs();
    const owner = active.find((item) => item.configId === configId);
    const containerId = config.container_id ?? config.containerId ?? owner?.containerId ?? null;
    const integrationId = config.integration_id ?? config.integrationId ?? owner?.integrationId ?? null;
    if ((containerId !== null && typeof containerId !== "string") ||
        (integrationId !== null && typeof integrationId !== "string") ||
        (config.containerId != null && config.containerId !== containerId) ||
        (config.integrationId != null && config.integrationId !== integrationId)) throw new InvalidRemovalTarget();
    const metadata = await getGPSDeviceInfo(path);
    const receiverId = receiver ?? metadata?.receiver_id ?? metadata?.id ?? owner?.receiverId ?? path;
    const deviceId = device ?? receiverId;
    if (active.some((item) => item !== owner &&
        (item.configId === configId || item.path === path || item.deviceId === deviceId ||
          (item.receiverId ?? item.path) === receiverId))) {
      throw new InvalidRemovalTarget();
    }
    if (owner) {
      const previous = owner.path && GPS.gpsSerialPortMap[owner.path];
      if (!previous || previous.context.configId !== configId ||
          previous.context.deviceId !== owner.deviceId ||
          (owner.containerId && owner.containerId !== containerId) ||
          (owner.integrationId && owner.integrationId !== integrationId)) {
        throw new InvalidRemovalTarget();
      }
      if (owner.path !== path || owner.deviceId !== deviceId || previous.context.receiverId !== receiverId) {
        await previous.retireForReplacement({
          path, deviceId, receiverId, containerId, integrationId,
          persist: options.persist ?? true,
        });
      } else if (previous.stopped) {
        throw new InvalidRemovalTarget();
      }
    }
    const gps = await initializeClient(path);
    await gps.register({
      ...config, path, config_id: configId, receiver_id: receiverId, device_id: deviceId,
      container_id: containerId, integration_id: integrationId,
    } as GPSConfig, metadata, options);
    // An outstanding driver open must not hold the lifecycle queue hostage.
    return { ready: gps.start() };
  });
  return ready;
}

export class InvalidRemovalTarget extends Error {}
export class GPSCleanupPending extends Error {
  constructor() {
    super("GPS cleanup incomplete; retry the same request");
  }
}

interface ReplacementTarget {
  path: string;
  deviceId: string;
  receiverId: string;
  containerId: string | null;
  integrationId: string | null;
  persist: boolean;
}

export function gpsIdentity(config: Record<string, unknown>) {
  return {
    configId: exactSelector([config], "config_id", "configId", "id") ?? (config.path as string),
    receiver: exactSelector([config], "receiver_id", "receiverId"),
    device: exactSelector([config], "device_id", "deviceId"),
  };
}

function exactSelector(sources: Record<string, unknown>[], ...keys: string[]): string | undefined {
  let selected: string | undefined;
  for (const source of sources) {
    for (const key of keys) {
      if (!Object.hasOwn(source, key)) continue;
      const value = source[key];
      if (typeof value !== "string" || !value || value.trim() !== value ||
          (selected !== undefined && selected !== value)) throw new InvalidRemovalTarget();
      selected = value;
    }
  }
  return selected;
}

export async function deconfigureGPSDevice(
  payload: Record<string, unknown> = {},
  scope: Record<string, string> = {},
): Promise<{ success: true; removed: number; configId: string }> {
  return serializeLifecycle(() => removeTarget(payload, scope));
}

async function removeTarget(payload: Record<string, unknown>, scope: Record<string, string>) {
  if (!validSerialInput(payload) || "configs" in payload) throw new InvalidRemovalTarget();
  const sources = [payload];
  if ("config" in payload) {
    if (!validSerialInput(payload.config, true)) throw new InvalidRemovalTarget();
    sources.push(payload.config as Record<string, unknown>);
  }
  const path = exactSelector(sources, "path");
  const id = exactSelector(sources, "config_id", "configId", "id");
  if (!path || (!id && "config" in payload)) throw new InvalidRemovalTarget();
  // Legacy flat configs without a separate ID use the serial path as their ID.
  const configId = id ?? path;
  const deviceId = exactSelector(sources, "device_id", "deviceId");
  const receiverId = exactSelector(sources, "receiver_id", "receiverId");
  const gps = GPS.gpsSerialPortMap[path];
  const matches = getActiveConfigs().filter((item) => item.path === path || item.configId === configId);
  const [active] = matches;
  const scopes = [...sources, scope];
  const containers = new Set([
    exactSelector(scopes, "container_id", "containerId"), process.env.PIPHI_CONTAINER_ID,
    active?.containerId, gps?.context.containerId,
  ].filter(Boolean));
  const integrations = new Set([
    exactSelector(scopes, "integration_id", "integrationId"), process.env.PIPHI_INTEGRATION_ID,
    active?.integrationId, gps?.context.integrationId,
  ].filter(Boolean));
  if (containers.size > 1 || integrations.size > 1) throw new InvalidRemovalTarget();
  if (!gps && !active) return { success: true as const, removed: 0, configId };
  if (!gps || !active || matches.length !== 1 || active.path !== path ||
      active.configId !== configId || gps.context.configId !== configId ||
      (receiverId && receiverId !== gps.context.receiverId) ||
      (active.receiverId && active.receiverId !== gps.context.receiverId) ||
      active.deviceId !== gps.context.deviceId || (deviceId && deviceId !== active.deviceId)) {
    throw new InvalidRemovalTarget();
  }
  await gps.deconfigure();
  return { success: true as const, removed: 1, configId };
}

export async function refreshGPSDevice(
  target: { path?: string } = {},
): Promise<GPSRefreshResult> {
  requireHardwareMode();
  if (!validSerialInput(target)) return { success: false, message: "Invalid GPS serial path" };
  const gps = target.path
    ? GPS.gpsSerialPortMap[target.path]
    : Object.values(GPS.gpsSerialPortMap)[0];
  if (!gps) {
    return { success: false, message: "No configured GPS device found" };
  }
  if (!gps.serialPort.isOpen || gps.stopped) {
    return { success: false, message: "GPS receiver is unavailable", is_open: false };
  }
  const success = await gps.waitForPosition();
  return {
    success, path: gps.path, is_open: gps.serialPort.isOpen,
    ...(!success && { message: "No fresh GPS position received" }),
  };
}

export function setGPSTestHooksForTests(hooks: GPSTestHooks | null): void {
  gpsTestHooks = hooks;
}

export class GPS {
  static gpsSerialPortMap: Record<string, GPS> = Object.create(null);
  private connecting: Promise<void> | null = null;
  private opening = false;
  private closing: Promise<void> | null = null;
  private replacement: ReplacementTarget | null = null;
  private readonly startWaiters = new Set<() => void>();
  private readonly positionWaiters = new Set<(received: boolean) => void>();

  waitForPosition(): Promise<boolean> {
    return new Promise((resolve) => {
      const finish = (received: boolean) => {
        clearTimeout(timer);
        this.positionWaiters.delete(finish);
        resolve(received);
      };
      const timer = setTimeout(() => finish(false), 2500);
      this.positionWaiters.add(finish);
    });
  }

  path: string;
  context: GPSContext;
  discoveryMetadata: GPSDiscoveryDevice | null;
  serialPort: SerialConnection;
  parser: ReadlineParser;
  dataStream: unknown;
  onData: ((nmeaSentence: string) => Promise<void>) | null;
  fixState: FixState;
  lastTransitionState: string;
  reconnectAttempts: number;
  reconnectTimer: NodeJS.Timeout | null;
  freshnessTimer: NodeJS.Timeout | null;
  stopped: boolean;

  constructor(serialPort: string) {
    if (!serialPort) {
      throw new Error("No serial port specified");
    }

    try {
      this.path = serialPort;
      this.context = {
        configId: serialPort,
        deviceId: serialPort,
        receiverId: serialPort,
        containerId: null,
        integrationId: null,
        configName: serialPort,
        signature: null,
      };
      this.discoveryMetadata = null;
      this.serialPort = createSerialConnection(serialPort);
      this.dataStream = null;
      this.parser = this.serialPort.pipe(new ReadlineParser({ delimiter: "\n" }));
      GPS.gpsSerialPortMap[serialPort] = this;
      this.onData = null;
      this.fixState = createInitialFixState();
      this.lastTransitionState = "idle";
      this.reconnectAttempts = 0;
      this.reconnectTimer = null;
      this.freshnessTimer = null;
      this.stopped = false;

      this.serialPort.on("error", async (error: Error) => {
        if (this.stopped) return;
        this.markDisconnected("error");
        handle_runtime_error(new Error("GPS serial transport failed"));
        await emit_event({
          type: "gps_serial_error",
          severity: "error",
          device_id: this.context.deviceId,
          data: { receiver_id: this.context.receiverId, error_type: error.name },
        });
        this.scheduleReconnect();
      });
      this.serialPort.on("close", () => {
        if (this.stopped) return;
        this.markDisconnected("unavailable");
        this.scheduleReconnect();
      });
    } catch (error) {
      handle_runtime_error(error);
      throw error;
    }
  }

  getMergedFixSnapshot(): MergedFixSnapshot {
    return createMergedFixSnapshot(this.fixState);
  }

  private markDisconnected(status: "error" | "unavailable"): void {
    this.positionWaiters.forEach((finish) => finish(false));
    const { lastGoodFix } = this.fixState;
    this.fixState = { ...createInitialFixState(), lastGoodFix };
    this.lastTransitionState = status;
    updateDeviceRuntime(this.context.deviceId, {
      path: this.path,
      connected: false,
      fix_status: status,
      fix_details: {
        signal_state: status,
        fix_quality: status,
        position_source: lastGoodFix ? "last_known" : "none",
        stale: Boolean(lastGoodFix),
      },
    });
  }

  async refreshRuntimeState(snapshot = this.getMergedFixSnapshot()): Promise<void> {
    if (this.stopped || !this.serialPort.isOpen) return;
    const runtimePatch: Record<string, unknown> = {
      path: this.path,
      connected: this.serialPort.isOpen,
      fix_status: snapshot.metrics.fix_status,
      discovery: this.discoveryMetadata,
      fix_details: snapshot.fixDetails,
    };
    if (snapshot.signalState === "fixed" || snapshot.signalState === "stale") {
      runtimePatch.lastMetrics = snapshot.metrics;
    }
    updateDeviceRuntime(this.context.deviceId, runtimePatch);
  }

  async openSerialPort(): Promise<void> {
    if (this.stopped) return;
    requireSerialInput({ path: this.path });
    if (!this.serialPort.isOpen) {
      this.opening = true;
      try {
        await new Promise<void>((resolve, reject) => {
          this.serialPort.open((error) => error ? reject(error) : resolve());
        });
      } finally {
        this.opening = false;
      }
      if (this.stopped) {
        await this.closeTransport();
        return;
      }
      this.reconnectAttempts = 0;
      this.lastTransitionState = "idle";
      await this.refreshRuntimeState();
      if (this.stopped) return;
      await emit_event({
        type: "gps_serial_connected",
        device_id: this.context.deviceId,
        data: { receiver_id: this.context.receiverId },
      });
    }
  }

  async connectWithRecovery(): Promise<void> {
    if (this.stopped) return;
    if (this.connecting) return this.connecting;
    this.connecting = this.openSerialPort();
    try {
      await this.connecting;
    } catch (error) {
      if (this.stopped) {
        if (error instanceof GPSCleanupPending) handle_runtime_error(error);
        return;
      }
      handle_runtime_error(new Error("GPS receiver is unavailable"));
      this.markDisconnected("unavailable");
      this.scheduleReconnect();
    } finally {
      this.connecting = null;
    }
  }

  scheduleReconnect(): void {
    if (this.stopped || this.reconnectTimer) return;
    const baseDelay = Math.max(10, Number(process.env.GPS_RECONNECT_BASE_MS ?? 1000));
    const maxDelay = Math.max(baseDelay, Number(process.env.GPS_RECONNECT_MAX_MS ?? 30000));
    const delay = Math.min(maxDelay, baseDelay * 2 ** Math.min(this.reconnectAttempts, 8));
    this.reconnectAttempts += 1;
    this.reconnectTimer = setTimeout(async () => {
      this.reconnectTimer = null;
      await this.connectWithRecovery();
    }, delay);
    this.reconnectTimer.unref();
  }

  startFreshnessMonitor(): void {
    if (this.freshnessTimer) return;
    const interval = Math.max(50, Number(process.env.GPS_FRESHNESS_INTERVAL_MS ?? 5000));
    this.freshnessTimer = setInterval(async () => {
      if (this.stopped) return;
      if (!this.serialPort.isOpen) {
        if (this.lastTransitionState !== "unavailable" && this.lastTransitionState !== "error") {
          this.markDisconnected("unavailable");
          this.scheduleReconnect();
        }
        return;
      }
      const snapshot = this.getMergedFixSnapshot();
      if (snapshot.signalState === "fixed") await this.refreshRuntimeState(snapshot);
      else await this.publishFixSnapshot(snapshot);
    }, interval);
    this.freshnessTimer.unref();
  }

  async closeSerialPort(): Promise<void> {
    this.stopped = true;
    this.startWaiters.forEach((finish) => finish());
    this.positionWaiters.forEach((finish) => finish(false));
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.freshnessTimer) clearInterval(this.freshnessTimer);
    this.reconnectTimer = null;
    this.freshnessTimer = null;
    if (this.onData) {
      this.parser.off("data", this.onData);
      this.onData = null;
    }
    this.serialPort.unpipe?.(this.parser);
    updateDeviceRuntime(this.context.deviceId, {
      path: this.path,
      connected: false,
      fix_status: "stopped",
      discovery: this.discoveryMetadata,
      fix_details: {
        signal_state: "stopped",
        fix_quality: this.fixState.fixQuality,
        position_source: this.fixState.lastGoodFix ? "last_known" : "none",
      },
    });
    if (this.opening || this.closing) throw new GPSCleanupPending();
    await this.closeTransport();
  }

  private async closeTransport(): Promise<void> {
    if (!this.serialPort.isOpen) return;
    // A timeout releases the lifecycle queue, not ownership of the pending driver call.
    this.closing = new Promise<void>((resolve, reject) => {
      this.serialPort.close((error) => error || this.serialPort.isOpen ? reject(new GPSCleanupPending()) : resolve());
    }).finally(() => { this.closing = null; });
    let timer: NodeJS.Timeout | undefined;
    try {
      await Promise.race([
        this.closing,
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new GPSCleanupPending()), 500);
        }),
      ]);
    } catch {
      throw new GPSCleanupPending();
    } finally {
      clearTimeout(timer);
    }
  }

  async register(config: GPSConfig, metadata: GPSDiscoveryDevice | null, { persist = true } = {}): Promise<void> {
    requireSerialInput(config);
    this.discoveryMetadata = metadata;
    const stableDeviceId = config.receiver_id || this.discoveryMetadata?.id || config.path;
    this.context = {
      configId: config.config_id || config.id || config.path,
      deviceId: config.device_id || stableDeviceId,
      receiverId: stableDeviceId,
      containerId: config.container_id || null,
      integrationId: config.integration_id || null,
      configName: config.configName || config.path,
      signature: await sign_payload({ id: config.id || config.path, path: config.path }, config.secret),
    };
    upsertActiveConfig({
      configId: this.context.configId,
      deviceId: this.context.deviceId,
      ...(stableDeviceId !== this.path && { receiverId: stableDeviceId }),
      path: config.path,
      containerId: this.context.containerId,
      integrationId: this.context.integrationId,
      configName: this.context.configName,
    });
    updateDeviceRuntime(this.context.deviceId, {
      path: config.path,
      discovery: this.discoveryMetadata,
    });
    setRuntimeStatus("configured");
    await this.getRealTimeData(this.context.signature);
    if (persist) await persistConfigs(getActiveConfigs());
  }

  async start(): Promise<Record<string, unknown>> {
    let cancel!: () => void;
    const stopped = new Promise<void>((resolve) => { cancel = resolve; });
    this.startWaiters.add(cancel);
    try {
      await Promise.race([this.connectWithRecovery(), stopped]);
    } finally {
      this.startWaiters.delete(cancel);
    }
    if (this.stopped) throw new Error("GPS configuration was superseded");
    this.startFreshnessMonitor();
    await emit_event({
      type: "gps_configured",
      device_id: this.context.deviceId,
      data: {
        receiver_id: this.context.receiverId,
        container_id: this.context.containerId,
      },
    });
    return {
      success: true,
      device_id: this.context.deviceId,
      path: this.path,
      message: "GPS device configured successfully",
      device: this.discoveryMetadata,
    };
  }

  async retireForReplacement(target: ReplacementTarget): Promise<void> {
    // A failed removal never authorizes a new receiver. Only resume the same move.
    const pending = this.replacement;
    if (this.stopped && (!pending || pending.path !== target.path ||
        pending.deviceId !== target.deviceId || pending.receiverId !== target.receiverId ||
        pending.containerId !== target.containerId || pending.integrationId !== target.integrationId ||
        pending.persist !== target.persist)) throw new InvalidRemovalTarget();
    this.replacement = target;
    await this.deconfigure({ persist: target.persist });
  }

  async deconfigure({ persist = true } = {}): Promise<void> {
    if (GPS.gpsSerialPortMap[this.path] !== this) return;
    await this.closeSerialPort();
    // Keep the stopped owner addressable until the replacement file is durable.
    if (persist) {
      try {
        await persistConfigs(getActiveConfigs().filter((item) => item.deviceId !== this.context.deviceId));
      } catch {
        throw new GPSCleanupPending();
      }
    }
    removeActiveConfig(this.context.deviceId);
    delete GPS.gpsSerialPortMap[this.path];
    await emit_event({
      type: "gps_deconfigured",
      device_id: this.context.deviceId,
      data: { receiver_id: this.context.receiverId },
    });
    if (Object.keys(GPS.gpsSerialPortMap).length === 0) {
      setRuntimeStatus("idle");
    }
  }

  async emitTelemetry(metrics: FixMetrics, timestamp: string): Promise<void> {
    const telemetryPayload = {
      config_id: this.context.configId,
      device_id: this.context.deviceId,
      container_id: this.context.containerId,
      integration_id: this.context.integrationId,
      timestamp,
      metrics,
      units: buildUnits(metrics),
      signature: this.context.signature,
    };
    await send_telemetry(telemetryPayload);
  }

  async handleSignalTransition(snapshot: MergedFixSnapshot): Promise<void> {
    if (snapshot.signalState === this.lastTransitionState) {
      return;
    }
    this.lastTransitionState = snapshot.signalState;
    const eventType =
      snapshot.signalState === "fixed"
        ? "gps_fix_acquired"
        : snapshot.signalState === "stale"
          ? "gps_fix_stale"
          : "gps_searching";

    await emit_event({
      type: eventType,
      device_id: this.context.deviceId,
      data: {
        path: this.path,
        fix_status: snapshot.metrics.fix_status,
        fix_quality: snapshot.metrics.fix_quality,
        position_source: snapshot.metrics.position_source,
        satellites: snapshot.metrics.satellites ?? null,
        hdop: snapshot.metrics.hdop ?? null,
        fix_age_ms: snapshot.metrics.fix_age_ms ?? null,
      },
    });
  }

  async publishFixSnapshot(snapshot: MergedFixSnapshot): Promise<void> {
    if (this.stopped || !this.serialPort.isOpen) return;
    const previousSignalState = this.lastTransitionState;
    await this.refreshRuntimeState(snapshot);
    if (this.stopped || !this.serialPort.isOpen) return;
    await this.handleSignalTransition(snapshot);
    if (this.stopped || !this.serialPort.isOpen) return;
    if (snapshot.signalState === "fixed") {
      logger.info(
        `GPS fix acquired for receiver ${this.context.deviceId}; sending telemetry packet`,
      );
      await this.emitTelemetry(snapshot.metrics, snapshot.timestamp);
      return;
    }
    if (snapshot.signalState === "stale" && previousSignalState !== "stale") {
      await this.emitTelemetry(snapshot.metrics, snapshot.timestamp);
    }
  }

  async handleParsedSentence(parsed: unknown): Promise<void> {
    const result = applyParsedSentenceToFixState(this.fixState, parsed as never);
    if (!result.snapshot) {
      return;
    }
    this.fixState = result.fixState;
    await this.publishFixSnapshot(result.snapshot);
  }

  async getRealTimeData(signature: string | null): Promise<void> {
    if (this.onData) {
      this.parser.off("data", this.onData);
    }
    this.context.signature = signature;
    this.onData = async (nmeaSentence: string) => {
      if (this.stopped || !this.serialPort.isOpen) return;
      try {
        const result = processNmeaSentence(this.fixState, nmeaSentence);
        if (!result.snapshot) {
          return;
        }
        const previous = this.fixState.lastGoodFix?.tsMs ?? -Infinity;
        this.fixState = result.fixState;
        if (this.serialPort.isOpen && result.snapshot.signalState === "fixed" &&
            result.snapshot.tsMs > previous) {
          this.positionWaiters.forEach((finish) => finish(true));
        }
        await this.publishFixSnapshot(result.snapshot);
      } catch (error) {
        if (this.stopped) return;
        if (error instanceof Error && error.message.includes("No known parser for sentence ID")) {
          return;
        }
        handle_runtime_error(error);
      }
    };
    this.parser.on("data", this.onData);
  }
}
