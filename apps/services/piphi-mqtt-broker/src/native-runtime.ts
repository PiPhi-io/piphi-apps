import { execFile } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { createReadStream } from "node:fs";
import { lstat, readFile, realpath, statfs } from "node:fs/promises";
import { createServer } from "node:net";
import { join } from "node:path";
import { promisify } from "node:util";
import { setTimeout as pause } from "node:timers/promises";
import { connect } from "mqtt";

import { nativeAbsolutePath, type NativeBrokerPlan } from "./native-config.js";
import type { NativeGeneration } from "./native-generation.js";
import { windowsPermissionEnvironment } from "./native-permissions.js";
import type { NativeBrokerRuntime, NativeHealthCredentials } from "./native-worker.js";
import { startGuardedBroker } from "./native-guard-client.js";

const execute = promisify(execFile);
const failure = () => new Error("Native broker runtime failed");

async function verifyExecutable(plan: NativeBrokerPlan, value: string, expected: string): Promise<string> {
  const path = nativeAbsolutePath(value, plan.platform);
  if (process.platform !== plan.platform || !/^[a-f0-9]{64}$/.test(expected)) throw failure();
  const resolved = await realpath(path);
  if ((plan.platform === "win32" ? resolved.toLowerCase() : resolved) !== (plan.platform === "win32" ? path.toLowerCase() : path)) throw failure();
  const before = await lstat(path, { bigint: true });
  if (!before.isFile() || before.isSymbolicLink() || before.nlink !== 1n || before.size > 134_217_728n) throw failure();
  const digest = createHash("sha256");
  let count = 0;
  for await (const chunk of createReadStream(path)) {
    count += chunk.length;
    if (count > 134_217_728) throw failure();
    digest.update(chunk);
  }
  const after = await lstat(path, { bigint: true });
  if (before.ino !== after.ino || before.dev !== after.dev || before.size !== after.size || before.mtimeNs !== after.mtimeNs
    || after.nlink !== 1n || digest.digest("hex") !== expected) throw failure();
  return path;
}

async function available(generation: NativeGeneration): Promise<void> {
  await new Promise<void>((resolve, reject) => {
    const listener = createServer();
    listener.once("error", () => reject(failure()));
    listener.listen({ host: generation.connection.host, port: generation.connection.port, exclusive: true },
      () => listener.close(error => error ? reject(failure()) : resolve()));
  });
}

async function requireWindowsUserOwner(): Promise<void> {
  const environment = windowsPermissionEnvironment();
  const script = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.Owner.Value -ne $identity.User.Value) { throw 'Per-user default owner required' }
[Console]::Out.WriteLine('ok')
`;
  const task = execute(join(environment.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64"),
  ], { shell: false, windowsHide: true, timeout: 3000, maxBuffer: 4096, env: environment });
  task.child.stdin?.end();
  if ((await task).stdout.trim() !== "ok") throw failure();
}

function healthHost(generation: NativeGeneration): string {
  return generation.connection.host === "0.0.0.0" ? "127.0.0.1"
    : generation.connection.host === "::" ? "::1" : generation.connection.host;
}

async function probeOnce(
  generation: NativeGeneration, credentials: NativeHealthCredentials, signal: AbortSignal,
): Promise<void> {
  const material = async (role: string) => generation.files[role] ? readFile(generation.files[role]) : undefined;
  const ca = await material("ca.pem");
  const cert = generation.connection.mtls ? await material("health-cert.pem") : undefined;
  const key = generation.connection.mtls ? await material("health-key.pem") : undefined;
  if (signal.aborted) { key?.fill(0); throw failure(); }
  try {
    await new Promise<void>((resolve, reject) => {
      const token = randomUUID();
      let finished = false;
      const client = connect({
        protocol: generation.connection.tls ? "mqtts" : "mqtt", host: healthHost(generation), port: generation.connection.port,
        protocolVersion: 5, username: credentials.username, password: credentials.password,
        clientId: credentials.username, clean: true, reconnectPeriod: 0, connectTimeout: 3000,
        rejectUnauthorized: true, ca, cert, key,
        servername: generation.connection.serverName,
      });
      const finish = (error?: Error) => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        signal.removeEventListener("abort", aborted);
        client.end(true);
        error ? reject(error) : resolve();
      };
      const aborted = () => finish(failure());
      const timer = setTimeout(() => finish(failure()), 5000);
      signal.addEventListener("abort", aborted, { once: true });
      client.on("error", () => finish(failure()));
      client.once("close", () => { if (!finished) finish(failure()); });
      client.on("message", (topic, bytes) => {
        if (topic === credentials.topic && bytes.toString() === token) finish();
      });
      client.once("connect", () => {
        client.subscribe(credentials.topic, { qos: 1 }, (error, grants) => {
          if (error || !grants?.length || grants.some(grant => grant.qos === 128)) return finish(failure());
          client.publish(credentials.topic, token, { qos: 1, retain: false }, error => { if (error) finish(failure()); });
        });
      });
      if (signal.aborted) aborted();
    });
  } finally { key?.fill(0); }
}

async function probe(generation: NativeGeneration, credentials: NativeHealthCredentials, signal: AbortSignal): Promise<void> {
  while (!signal.aborted) {
    try {
      await probeOnce(generation, credentials, signal);
      return;
    } catch {
      if (signal.aborted) break;
      await pause(150, undefined, { signal }).catch(() => {});
    }
  }
  throw failure();
}

/** Explicit developer-supplied binary only; not an artifact admission policy. */
export async function createNativeBrokerRuntime(
  plan: NativeBrokerPlan, options: { executable: string; sha256: string; shutdownTimeoutMs?: number },
): Promise<NativeBrokerRuntime> {
  try {
    const executable = await verifyExecutable(plan, options.executable, options.sha256);
    // Broker-created persistence files must have the same per-user owner as
    // the managed state. Do not launch under a group-default/elevated token.
    if (plan.platform === "win32") await requireWindowsUserOwner();
    const shutdown = options.shutdownTimeoutMs ?? 5000;
    if (!Number.isSafeInteger(shutdown) || shutdown < 100 || shutdown > 60_000) throw failure();
    return {
      probe,
      start: async generation => {
        await available(generation);
        if (plan.config.persistence) {
          const storage = await statfs(plan.dataDir, { bigint: true });
          if (storage.bavail * storage.bsize < BigInt(plan.config.minimumFreeBytes)) throw failure();
        }
        return startGuardedBroker({
          executable, args: ["-c", generation.brokerConfigPath], cwd: plan.dataDir,
          platform: plan.platform, shutdownTimeoutMs: shutdown,
        });
      },
    };
  } catch { throw failure(); }
}
