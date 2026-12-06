import { lstat, readFile, realpath } from "node:fs/promises";
import { join } from "node:path";
import { nativeAbsolutePath, nativePathWithin, type NativePlatform } from "./native-config.js";

const fields = new Set([
  "PORT", "MQTT_HOST", "MQTT_AUTH_POLICY_FILE", "MQTT_ALLOW_PLAINTEXT",
  "MQTT_TLS_ENABLED", "MQTT_TLS_CA_FILE", "MQTT_TLS_CERT_FILE", "MQTT_TLS_KEY_FILE",
  "MQTT_TLS_SERVER_NAME",
]);
export function parseManagedInputs(raw: string): { ownershipToken: string; environment: NodeJS.ProcessEnv } {
  const value = JSON.parse(raw);
  if (!value || Object.keys(value).sort().join(",") !== "environment,ownership_token"
    || typeof value.ownership_token !== "string"
    || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(value.ownership_token)
    || !value.environment || Array.isArray(value.environment) || typeof value.environment !== "object"
    || Object.entries(value.environment).some(([key, item]) => !fields.has(key) || typeof item !== "string" || item.length > 4096)) {
    throw new Error("Invalid managed MQTT inputs");
  }
  return { ownershipToken: value.ownership_token, environment: { ...value.environment } };
}
export async function loadManagedInputs(stateRoot: string, filename: string, platform: NativePlatform) {
  const root = nativeAbsolutePath(stateRoot, platform);
  const path = nativeAbsolutePath(filename, platform);
  if (!nativePathWithin(join(root, "secrets"), path, platform)) throw new Error("Invalid managed MQTT inputs");
  const before = await lstat(path, { bigint: true });
  if (!before.isFile() || before.isSymbolicLink() || before.nlink !== 1n || before.size > 65536n
    || (await realpath(path)).toLowerCase() !== path.toLowerCase()) throw new Error("Invalid managed MQTT inputs");
  const raw = await readFile(path, "utf8");
  const after = await lstat(path, { bigint: true });
  if (before.ino !== after.ino || before.dev !== after.dev || before.mtimeNs !== after.mtimeNs
    || before.size !== after.size || Buffer.byteLength(raw) > 65536) throw new Error("Invalid managed MQTT inputs");
  return parseManagedInputs(raw);
}
