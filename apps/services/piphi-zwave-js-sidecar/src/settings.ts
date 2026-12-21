import { isAbsolute, normalize } from "node:path";

export const integrationId = "piphi-zwave-js-sidecar";
export const integrationName = "Piphi Zwave Js Sidecar";
export const integrationVersion = "0.4.0";
export const projectKind = "sidecar";
export const projectPreset = "sidecar-worker";
export const projectDomain = "sidecar-service";
export const defaultPort = 4211;

// Pin configuration and receipts to one root for this process's lifetime.
const configuredState = process.env.PIPHI_ZWAVE_STATE_DIR;
export const stateDirectory = configuredState && isAbsolute(configuredState) && !configuredState.includes("\0") &&
  (process.platform !== "win32" || /^[a-z]:[\\/]/i.test(configuredState))
  ? normalize(configuredState) : undefined;

export function requireStateDirectory(): string {
  if (!stateDirectory) throw Object.assign(new Error("controller_state_directory_required"), { statusCode: 503 });
  return stateDirectory;
}

export function runtimePort(): number {
  const raw = process.env.PORT;
  if (raw === undefined) return defaultPort;
  if (!/^\d+$/.test(raw)) throw new RangeError("PORT must be an integer between 1 and 65535.");
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    throw new RangeError("PORT must be an integer between 1 and 65535.");
  }
  return value;
}
