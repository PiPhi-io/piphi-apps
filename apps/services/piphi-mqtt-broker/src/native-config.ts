import { isIP } from "node:net";
import { posix, win32 } from "node:path";

import { loadBrokerConfig, type BrokerConfig } from "./config.js";
import { renderMosquittoConfig } from "./mosquitto.js";

export type NativePlatform = "win32" | "darwin";
export interface NativeBrokerPlan {
  readonly ownershipToken?: string;
  readonly platform: NativePlatform;
  readonly stateRoot: string;
  readonly configDir: string;
  readonly dataDir: string;
  readonly secretsDir: string;
  readonly config: Readonly<BrokerConfig>;
}

const inputFields = {
  MQTT_PASSWORD_SECRET_FILE: "passwordSecretFile",
  MQTT_AUTH_POLICY_FILE: "authPolicyFile",
  MQTT_TLS_CA_FILE: "tlsCaFile",
  MQTT_TLS_CERT_FILE: "tlsCertFile",
  MQTT_TLS_KEY_FILE: "tlsKeyFile",
  MQTT_HEALTH_TLS_CERT_FILE: "healthTlsCertFile",
  MQTT_HEALTH_TLS_KEY_FILE: "healthTlsKeyFile",
} as const;
const managedFields = [
  "MQTT_IDENTITY_ROOT", "MQTT_IDENTITY_CANDIDATE_DIR", "MQTT_PERSISTENCE_LOCATION",
  "MQTT_CONFIG_OUTPUT", "MQTT_READINESS_STATE_PATH",
] as const;
const deviceName = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i;

export function nativeAbsolutePath(value: string, platform: NativePlatform): string {
  const fail = () => { throw new Error("Invalid native path"); };
  if (typeof value !== "string" || !value || value.length > 4096 || /[\x00-\x1f\x7f"#]/.test(value)) fail();
  if (platform === "win32") {
    // No UNC/device namespace, drive-relative path, alternate stream, or Win32
    // normalization alias. Use forward slashes only when rendering Mosquitto.
    if (!/^[A-Za-z]:[\\/]/.test(value) || value.slice(2).includes(":")) fail();
    const parts = value.slice(3).split(/[\\/]/);
    if (!parts.length || parts.some(p => !p || p === "." || p === ".." || /[<>|?*]/.test(p) || /[. ]$/.test(p) || deviceName.test(p))) fail();
    return win32.normalize(value);
  }
  if (platform !== "darwin" || !value.startsWith("/") || value.includes("\\") || value === "/") fail();
  if (value.slice(1).split("/").some(p => !p || p === "." || p === ".." || p.trim() !== p)) fail();
  return posix.normalize(value);
}

export function nativePathWithin(root: string, value: string, platform: NativePlatform): boolean {
  const path = platform === "win32" ? win32 : posix;
  const relative = path.relative(root, value);
  return relative !== "" && relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

function configPath(value: string): string {
  return value.replaceAll("\\", "/");
}

/**
 * Pure planning only. This does not create directories, read secrets, provision
 * permissions, or grant permission to launch. Do not pass this host plan to the
 * container identity/CLI helpers: their Linux transaction model is unchanged.
 */
export function loadNativeBrokerConfig(
  options: { platform: NativePlatform; stateRoot: string; allowLanBinding?: boolean },
  env: NodeJS.ProcessEnv = process.env,
): NativeBrokerPlan {
  if (!options || !["win32", "darwin"].includes(options.platform)) throw new Error("Unsupported native platform");
  if (options.allowLanBinding !== undefined && typeof options.allowLanBinding !== "boolean") throw new Error("Invalid binding policy");
  const platform = options.platform;
  const path = platform === "win32" ? win32 : posix;
  const stateRoot = nativeAbsolutePath(options.stateRoot, platform);
  for (const name of managedFields) {
    if (env[name] !== undefined) throw new Error("Native state paths are managed by the host plan");
  }
  if (env.MQTT_PASSWORD !== undefined) throw new Error("Native passwords require a private secret file");
  const host = env.MQTT_HOST ?? "127.0.0.1";
  if (!isIP(host)) throw new Error("Native MQTT binding requires a literal IP address");
  if (host !== "127.0.0.1" && host !== "::1" && options.allowLanBinding !== true) {
    throw new Error("Non-loopback MQTT binding requires an explicit host policy");
  }
  const configDir = path.join(stateRoot, "config");
  const dataDir = path.join(stateRoot, "data");
  const secretsDir = path.join(stateRoot, "secrets");
  const inputs: Partial<BrokerConfig> = {};
  const validationEnv: NodeJS.ProcessEnv = { ...env, MQTT_HOST: host };
  for (const [name, field] of Object.entries(inputFields)) {
    const value = env[name];
    if (value !== undefined) {
      const canonical = nativeAbsolutePath(value, platform);
      if (!nativePathWithin(secretsDir, canonical, platform)) throw new Error("Native inputs must be inside the instance secrets directory");
      Object.assign(inputs, { [field]: configPath(canonical) });
      // Reuse the unchanged scalar/auth/TLS/resource validator with fixed
      // virtual paths, then substitute independently validated native paths.
      validationEnv[name] = `/run/secrets/${name}`;
    }
  }
  const base = loadBrokerConfig(validationEnv);
  const identityRoot = configPath(path.join(configDir, "identity"));
  const config = Object.freeze({
    ...base, ...inputs,
    host, persistenceLocation: `${configPath(dataDir)}/`,
    identityRoot, identityCandidateDir: `${identityRoot}/candidate`,
    passwordFile: `${identityRoot}/current/passwordfile`,
    aclFile: `${identityRoot}/current/aclfile`,
    configOutputPath: configPath(path.join(configDir, "mosquitto.conf")),
    readinessStatePath: configPath(path.join(dataDir, ".piphi-readiness.json")),
  });
  return Object.freeze({ platform, stateRoot, configDir, dataDir, secretsDir, config });
}

export function renderNativeBrokerConfig(plan: NativeBrokerPlan): string {
  return renderMosquittoConfig(plan.config);
}
