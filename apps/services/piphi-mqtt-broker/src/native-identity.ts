import { createHash, pbkdf2, randomBytes } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open, realpath } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";

import { nativeAbsolutePath, nativePathWithin, type NativeBrokerPlan } from "./native-config.js";
import { parseIdentityPolicy, renderIdentityAcl, type IdentityPolicy } from "./identity.js";

const derive = promisify(pbkdf2);
const invalid = () => new Error("Native identity material is invalid");
const utf8 = (bytes: Uint8Array) => new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);

function secretPath(value: unknown, plan: NativeBrokerPlan): string {
  if (typeof value !== "string") throw invalid();
  const path = nativeAbsolutePath(value, plan.platform);
  if (!nativePathWithin(plan.secretsDir, path, plan.platform)) throw invalid();
  return path;
}

/** Pure adapter: only the unchanged parser sees virtual Linux paths. */
export function parseNativeIdentityPolicy(raw: string, plan: NativeBrokerPlan): IdentityPolicy {
  try {
    if (typeof raw !== "string" || Buffer.byteLength(raw) > 1_048_576) throw invalid();
    const document: unknown = JSON.parse(raw);
    if (!document || typeof document !== "object" || Array.isArray(document)) throw invalid();
    const object = document as Record<string, unknown>;
    if (!Array.isArray(object.principals)) throw invalid();
    const paths: string[] = [];
    const principals = object.principals.map((item: unknown, index: number) => {
      if (!item || typeof item !== "object" || Array.isArray(item)) throw invalid();
      const record = item as Record<string, unknown>;
      paths.push(secretPath(record.password_secret_file, plan));
      return { ...record, password_secret_file: `/run/secrets/principal-${index}` };
    });
    const parsed = parseIdentityPolicy(JSON.stringify({ ...object, principals }), { ...plan.config });
    return {
      ...parsed,
      sourceDigest: createHash("sha256").update(raw).digest("hex"),
      principals: parsed.principals.map((principal, index) => ({ ...principal, passwordSecretFile: paths[index] })),
    };
  } catch {
    // The container parser's errors can echo policy values. Never forward them.
    throw new Error("Native identity policy is invalid");
  }
}

/**
 * Bounded snapshot read for use inside the scoped state owner, not independent
 * startup admission. Privacy/ancestor inspection belongs to withNativeState.
 */
export async function readNativePrivateFile(
  plan: NativeBrokerPlan, value: string, maximum: number, area: "secrets" | "identity" = "secrets",
): Promise<Buffer> {
  try {
    if (process.platform !== plan.platform || !Number.isSafeInteger(maximum) || maximum < 1 || maximum > 1_048_576) throw invalid();
    const path = nativeAbsolutePath(value, plan.platform);
    const root = area === "secrets" ? plan.secretsDir : join(plan.configDir, "identity");
    if (!nativePathWithin(root, path, plan.platform)) throw invalid();
    const resolved = await realpath(path);
    const equal = (a: string, b: string) => plan.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b;
    if (!equal(resolved, path)) throw invalid();
    const lexical = await lstat(path, { bigint: true });
    if (!lexical.isFile() || lexical.isSymbolicLink() || lexical.nlink !== 1n || lexical.size > BigInt(maximum)) throw invalid();
    const handle = await open(path, constants.O_RDONLY | (plan.platform === "darwin" ? constants.O_NOFOLLOW : 0));
    try {
      const before = await handle.stat({ bigint: true });
      if (before.ino !== lexical.ino || before.dev !== lexical.dev || !before.isFile() || before.nlink !== 1n || before.size > BigInt(maximum)) throw invalid();
      const bytes = Buffer.alloc(Number(before.size) + 1);
      let count = 0;
      while (count < bytes.length) {
        const { bytesRead } = await handle.read(bytes, count, bytes.length - count, count);
        if (!bytesRead) break;
        count += bytesRead;
      }
      const after = await handle.stat({ bigint: true });
      if (BigInt(count) !== before.size || after.size !== before.size || after.mtimeNs !== before.mtimeNs || after.nlink !== 1n) throw invalid();
      return bytes.subarray(0, count);
    } finally {
      await handle.close();
    }
  } catch {
    throw invalid();
  }
}

/** Pinned Mosquitto 2.0.22 $7$ format; no subprocess or plaintext disk file. */
export async function encodeNativePasswordRow(username: string, password: Uint8Array, salt: Uint8Array = randomBytes(12)): Promise<string> {
  let copy: Buffer | undefined;
  try {
    if (typeof username !== "string" || !/^[A-Za-z0-9._-]{1,128}$/.test(username) || !(password instanceof Uint8Array)
      || !password.byteLength || password.byteLength > 8192 || !(salt instanceof Uint8Array) || salt.byteLength !== 12) throw invalid();
    copy = Buffer.from(password);
    if (/[\r\n\0]/.test(utf8(copy))) throw invalid();
    const frozenSalt = Buffer.from(salt);
    const hash = await derive(copy, frozenSalt, 210_000, 64, "sha512");
    return `${username}:$7$210000$${frozenSalt.toString("base64")}$${hash.toString("base64")}\n`;
  } catch {
    throw invalid();
  } finally {
    copy?.fill(0);
  }
}

async function loadNativePolicy(plan: NativeBrokerPlan): Promise<IdentityPolicy> {
    if (plan.config.authPolicyFile) {
      const raw = await readNativePrivateFile(plan, plan.config.authPolicyFile, 1_048_576);
      return parseNativeIdentityPolicy(utf8(raw), plan);
    } else {
      if (!plan.config.username || !plan.config.passwordSecretFile || plan.config.password !== null) throw invalid();
      return {
        schemaVersion: 1, sourceDigest: "native-single-principal",
        principals: [{
          username: plan.config.username,
          passwordSecretFile: secretPath(plan.config.passwordSecretFile, plan),
          namespace: "legacy", health: true,
          read: [`${plan.config.topicPrefix}/#`], write: [`${plan.config.topicPrefix}/#`],
        }],
      };
    }
}

/** Scoped worker memory only: never serialize these credentials in a generation. */
export async function loadNativeHealthCredentials(plan: NativeBrokerPlan): Promise<{ username: string; password: Buffer; topic: string }> {
  try {
    const policy = await loadNativePolicy(plan);
    const health = policy.principals.find(principal => principal.health);
    if (!health) throw invalid();
    const raw = await readNativePrivateFile(plan, health.passwordSecretFile, 8192);
    try {
      const password = Buffer.from(utf8(raw).replace(/[\r\n]+$/, ""), "utf8");
      if (!password.length || /[\r\n\0]/.test(utf8(password))) { password.fill(0); throw invalid(); }
      return { username: health.username, password, topic: `${plan.config.topicPrefix}/_health/round-trip` };
    } finally { raw.fill(0); }
  } catch { throw invalid(); }
}

/** Call only while holding withNativeState; never a native launch entrypoint. */
export async function loadNativeIdentityMaterial(plan: NativeBrokerPlan): Promise<{ passwordFile: Buffer; aclFile: Buffer }> {
  try {
    const policy = await loadNativePolicy(plan);
    const rows: string[] = [];
    const snapshots = new Map<string, Buffer>();
    try {
      for (const principal of policy.principals) {
        const key = plan.platform === "win32" ? principal.passwordSecretFile.toLowerCase() : principal.passwordSecretFile;
        let password = snapshots.get(key);
        if (!password) {
          const raw = await readNativePrivateFile(plan, principal.passwordSecretFile, 8192);
          try {
            password = Buffer.from(utf8(raw).replace(/[\r\n]+$/, ""), "utf8");
            snapshots.set(key, password);
          } finally {
            raw.fill(0);
          }
        }
        rows.push(await encodeNativePasswordRow(principal.username, password));
      }
    } finally {
      for (const password of snapshots.values()) password.fill(0);
    }
    const passwordFile = Buffer.from(rows.join(""));
    const aclFile = Buffer.from(renderIdentityAcl(policy));
    if (passwordFile.length > 1_048_576 || aclFile.length > 1_048_576) throw invalid();
    return { passwordFile, aclFile };
  } catch {
    throw invalid();
  }
}
