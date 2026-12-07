import { createHash, createPrivateKey, randomUUID, X509Certificate } from "node:crypto";
import { lstat } from "node:fs/promises";
import { isIP } from "node:net";
import { posix, win32 } from "node:path";
import { createSecureContext } from "node:tls";

import type { NativeBrokerPlan } from "./native-config.js";
import { loadNativeIdentityMaterial, readNativePrivateFile } from "./native-identity.js";
import { NativeStateRecoveryRequired, withNativeState } from "./native-state.js";
import { renderMosquittoConfig } from "./mosquitto.js";

const roles = ["passwordfile", "aclfile", "broker.conf", "ca.pem", "server-cert.pem", "server-key.pem", "health-cert.pem", "health-key.pem"] as const;
type Role = typeof roles[number];
interface Connection { host: string; port: number; tls: boolean; mtls: boolean; serverName?: string }
interface Descriptor {
  schemaVersion: 1;
  id: string;
  connection: Connection;
  files: { role: Role; sha256: string; size: number }[];
}
type RecordState =
  | { schemaVersion: 1; phase: "committed"; current: string | null }
  | { schemaVersion: 1; phase: "pending"; token: string; previous: string | null; candidate: string };
type Pending = Extract<RecordState, { phase: "pending" }>;
const invalid = () => new Error("Native generation transaction is invalid");
const validId = (value: unknown): value is string => typeof value === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value);
const encode = (value: unknown) => Buffer.from(JSON.stringify(value) + "\n");
const decode = (bytes: Uint8Array): unknown => JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
const hash = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");
const relativeFile = (id: string, role: Role | "manifest.json") => {
  if (!validId(id)) throw invalid();
  return `config/identity/generation-${id}.${role}`;
};
const fullPath = (plan: NativeBrokerPlan, path: string) =>
  (plan.platform === "win32" ? win32 : posix).join(plan.stateRoot, ...path.split("/"));
const configPath = (value: string) => value.replaceAll("\\", "/");

export interface NativeGeneration {
  readonly id: string;
  readonly brokerConfigPath: string;
  readonly files: Readonly<Record<string, string>>;
  readonly connection: Readonly<Connection>;
}
export interface NativeGenerationDraft {
  readonly id: string;
  readonly files: Readonly<Record<string, Buffer>>;
  readonly descriptor: Readonly<Descriptor>;
}
export interface NativeIdentityTransaction {
  prepare(): Promise<NativeGeneration>;
  activate(id: string): Promise<NativeGeneration>;
  commit(): Promise<void>;
  rollback(): Promise<void>;
  resolveCommitted(): Promise<NativeGeneration | null>;
}
function checkRoles(inventory: readonly string[], connection: Connection): void {
  const names = new Set(inventory);
  if (names.size !== inventory.length || inventory.some(role => !roles.includes(role as Role))
    || !["passwordfile", "aclfile", "broker.conf"].every(role => names.has(role))) throw invalid();
  const has = (role: string) => names.has(role);
  if (connection.tls) {
    if (!has("server-cert.pem") || !has("server-key.pem")
      || has("health-cert.pem") !== has("health-key.pem")
      || (connection.mtls && (!has("ca.pem") || !has("health-cert.pem")))) throw invalid();
  } else if (connection.mtls || inventory.some(role => role.endsWith(".pem"))) throw invalid();
}

/** Pure material compiler. The descriptor contains hashes/roles, not keys. */
export function buildNativeGeneration(
  plan: NativeBrokerPlan, identity: { passwordFile: Buffer; aclFile: Buffer },
  tls: Readonly<Record<string, Buffer>>, id: string = randomUUID(),
): NativeGenerationDraft {
  try {
    if (!validId(id)) throw invalid();
    const connection: Connection = {
      host: plan.config.host, port: plan.config.port, tls: plan.config.tlsEnabled, mtls: plan.config.tlsRequireClientCertificate,
      ...(plan.config.tlsServerName ? { serverName: plan.config.tlsServerName } : {}),
    };
    const files: Record<string, Buffer> = {
      passwordfile: Buffer.from(identity.passwordFile), aclfile: Buffer.from(identity.aclFile),
    };
    const rows = files.passwordfile.toString("utf8").split("\n");
    if (rows.pop() !== "" || !rows.length || rows.some(row =>
      !/^[A-Za-z0-9._-]{1,128}:\$7\$210000\$[A-Za-z0-9+/]{16}\$[A-Za-z0-9+/]{86}==$/.test(row))) throw invalid();
    if (!files.aclfile.length || files.aclfile.includes(0)) throw invalid();
    for (const [role, bytes] of Object.entries(tls)) {
      if (!roles.includes(role as Role) || !role.endsWith(".pem") || !Buffer.isBuffer(bytes)) throw invalid();
      files[role] = Buffer.from(bytes);
    }
    // Include broker.conf in the role contract before rendering it.
    checkRoles([...Object.keys(files), "broker.conf"], connection);
    if (connection.tls) {
      const match = (cert: Buffer, key: Buffer) => {
        if (!new X509Certificate(cert).checkPrivateKey(createPrivateKey(key))) throw invalid();
        createSecureContext({ cert, key, ca: files["ca.pem"], minVersion: "TLSv1.2" });
      };
      match(files["server-cert.pem"], files["server-key.pem"]);
      if (files["ca.pem"]) new X509Certificate(files["ca.pem"]);
      if (files["health-cert.pem"]) match(files["health-cert.pem"], files["health-key.pem"]);
    }
    const path = (role: Role): string => configPath(fullPath(plan, relativeFile(id, role)));
    const optional = (role: Role) => files[role] ? path(role) : null;
    files["broker.conf"] = Buffer.from(renderMosquittoConfig({
      ...plan.config, passwordFile: path("passwordfile"), aclFile: path("aclfile"),
      configOutputPath: path("broker.conf"),
      tlsCertFile: optional("server-cert.pem"), tlsKeyFile: optional("server-key.pem"), tlsCaFile: optional("ca.pem"),
      healthTlsCertFile: optional("health-cert.pem"), healthTlsKeyFile: optional("health-key.pem"),
    }));
    if (Object.values(files).some(bytes => !bytes.length || bytes.length > 1_048_576)) throw invalid();
    const descriptor: Descriptor = {
      schemaVersion: 1, id, connection,
      files: roles.filter(role => files[role]).map(role => ({ role, sha256: hash(files[role]), size: files[role].length })),
    };
    return Object.freeze({ id, files: Object.freeze(files), descriptor });
  } catch {
    throw invalid();
  }
}

function parseRecord(raw: unknown): RecordState {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw invalid();
  const item = raw as Record<string, unknown>;
  if (item.schemaVersion !== 1) throw invalid();
  if (item.phase === "committed" && (item.current === null || validId(item.current))) {
    return { schemaVersion: 1, phase: "committed", current: item.current };
  }
  if (item.phase === "pending" && validId(item.token) && (item.previous === null || validId(item.previous))
    && validId(item.candidate) && item.previous !== item.candidate) {
    return { schemaVersion: 1, phase: "pending", token: item.token, previous: item.previous, candidate: item.candidate };
  }
  throw invalid();
}

export function recoverNativeIdentityRecord(raw: string): string {
  try {
    const record = parseRecord(JSON.parse(raw));
    return encode(record.phase === "pending"
      ? { schemaVersion: 1, phase: "committed", current: record.previous } : record).toString();
  } catch {
    throw invalid();
  }
}

async function resolveGeneration(plan: NativeBrokerPlan, id: string): Promise<NativeGeneration> {
  const raw = decode(await readNativePrivateFile(plan, fullPath(plan, relativeFile(id, "manifest.json")), 8192, "identity"));
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw invalid();
  const object = raw as Descriptor;
  if (object.schemaVersion !== 1 || object.id !== id || !Array.isArray(object.files) || object.files.length > roles.length
    || !object.connection || !isIP(object.connection.host) || !Number.isSafeInteger(object.connection.port)
    || object.connection.port < 1 || object.connection.port > 65535
    || typeof object.connection.tls !== "boolean" || typeof object.connection.mtls !== "boolean") throw invalid();
  if (object.files.some(entry => !entry || typeof entry !== "object")) throw invalid();
  if (object.connection.serverName !== undefined && (
    typeof object.connection.serverName !== "string" || !/^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$/.test(object.connection.serverName)
  )) throw invalid();
  checkRoles(object.files.map(entry => entry.role), object.connection);
  const files: Record<string, string> = {};
  for (const entry of object.files) {
    if (!/^[a-f0-9]{64}$/.test(entry.sha256) || !Number.isSafeInteger(entry.size) || entry.size < 1 || entry.size > 1_048_576) throw invalid();
    const path = fullPath(plan, relativeFile(id, entry.role));
    const bytes = await readNativePrivateFile(plan, path, 1_048_576, "identity");
    try {
      if (bytes.length !== entry.size || hash(bytes) !== entry.sha256) throw invalid();
    } finally {
      bytes.fill(0);
    }
    files[entry.role] = path;
  }
  return Object.freeze({
    id, files: Object.freeze(files), brokerConfigPath: files["broker.conf"],
    connection: Object.freeze({ ...object.connection }),
  });
}

export async function withNativeIdentityTransaction<T>(
  plan: NativeBrokerPlan, action: (tx: NativeIdentityTransaction) => Promise<T>,
): Promise<T> {
  return withNativeState(plan, async state => {
    const recordPath = fullPath(plan, "config/identity/state.json");
    let ownedPending: Pending | undefined;
    let accepting = true;
    let queue: Promise<void> = Promise.resolve();
    let callbackError: { value: unknown } | undefined;
    const readRecord = async () => parseRecord(decode(await readNativePrivateFile(plan, recordPath, 8192, "identity")));
    const writeRecord = (record: RecordState) => state.replacePrivate("config/identity/state.json", encode(record));
    const resolve = (id: string | null) => id === null ? Promise.resolve(null) : resolveGeneration(plan, id);
    const matches = (record: RecordState, expected: Pending): record is Pending => record.phase === "pending"
      && record.token === expected.token && record.previous === expected.previous && record.candidate === expected.candidate;
    const rollbackOwned = async () => {
      if (!ownedPending) return;
      const current = await readRecord();
      if (current.phase === "committed") { ownedPending = undefined; return; }
      if (!matches(current, ownedPending)) throw invalid();
      await resolve(current.previous);
      await writeRecord({ schemaVersion: 1, phase: "committed", current: current.previous });
      ownedPending = undefined;
    };
    const run = <R>(operation: () => Promise<R>): Promise<R> => {
      if (!accepting) return Promise.reject(invalid());
      const pending = queue.then(operation).catch(() => { throw invalid(); });
      queue = pending.then(() => {}, () => {});
      return pending;
    };
    try {
      const existing = await lstat(recordPath).catch((error: NodeJS.ErrnoException) => {
        if (error.code === "ENOENT") return null;
        throw error;
      });
      if (!existing) await state.createPrivate("config/identity/state.json", encode({ schemaVersion: 1, phase: "committed", current: null }));
      const initial = await readRecord();
      if (initial.phase === "pending") {
        await resolve(initial.previous);
        await writeRecord(parseRecord(JSON.parse(recoverNativeIdentityRecord(JSON.stringify(initial)))));
      } else {
        await resolve(initial.current);
      }
      const tx: NativeIdentityTransaction = Object.freeze({
        prepare: () => run(async () => {
          const identity = await loadNativeIdentityMaterial(plan);
          const tls: Record<string, Buffer> = {};
          const inputs = [
            ["ca.pem", plan.config.tlsCaFile], ["server-cert.pem", plan.config.tlsCertFile],
            ["server-key.pem", plan.config.tlsKeyFile], ["health-cert.pem", plan.config.healthTlsCertFile],
            ["health-key.pem", plan.config.healthTlsKeyFile],
          ] as const;
          try {
            if (plan.config.tlsEnabled) {
              const snapshots = new Map<string, Buffer>();
              for (const [role, path] of inputs) if (path) {
                const key = plan.platform === "win32" ? path.toLowerCase() : path;
                let bytes = snapshots.get(key);
                if (!bytes) {
                  bytes = await readNativePrivateFile(plan, path, 1_048_576);
                  snapshots.set(key, bytes);
                }
                tls[role] = bytes;
              }
            }
            const draft = buildNativeGeneration(plan, identity, tls);
            try {
              for (const [role, bytes] of Object.entries(draft.files)) await state.createPrivate(relativeFile(draft.id, role as Role), bytes);
              // Descriptor last: incomplete candidate files are never selectable.
              await state.createPrivate(relativeFile(draft.id, "manifest.json"), encode(draft.descriptor));
              return await resolveGeneration(plan, draft.id);
            } finally {
              for (const bytes of Object.values(draft.files)) bytes.fill(0);
            }
          } finally {
            identity.passwordFile.fill(0);
            identity.aclFile.fill(0);
            for (const bytes of Object.values(tls)) bytes.fill(0);
          }
        }),
        activate: (id: string) => run(async () => {
          const current = await readRecord();
          if (current.phase !== "committed" || current.current === id) throw invalid();
          await resolve(current.current);
          const candidate = await resolveGeneration(plan, id);
          const pending: Pending = { schemaVersion: 1, phase: "pending", token: randomUUID(), previous: current.current, candidate: id };
          ownedPending = pending;
          await writeRecord(pending);
          return candidate;
        }),
        commit: () => run(async () => {
          if (!ownedPending) throw invalid();
          const current = await readRecord();
          if (!matches(current, ownedPending)) throw invalid();
          await resolveGeneration(plan, current.candidate);
          await writeRecord({ schemaVersion: 1, phase: "committed", current: current.candidate });
          ownedPending = undefined;
        }),
        rollback: () => run(rollbackOwned),
        resolveCommitted: () => run(async () => {
          const current = await readRecord();
          if (current.phase !== "committed") throw invalid();
          return resolve(current.current);
        }),
      });
      try {
        return await action(tx);
      } catch (error) {
        callbackError = { value: error };
        throw error;
      } finally {
        accepting = false;
        await queue;
        if (!(callbackError?.value instanceof NativeStateRecoveryRequired)) await rollbackOwned();
      }
    } catch (error) {
      if (callbackError && callbackError.value === error) throw error;
      throw invalid();
    }
  });
}
