import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { link, lstat, open, readFile, rename, unlink } from "node:fs/promises";
import { dirname, join, relative, sep } from "node:path";
import { promisify } from "node:util";

import { nativeAbsolutePath, nativePathWithin, type NativeBrokerPlan } from "./native-config.js";
import { inspectNativeState, windowsPermissionEnvironment } from "./native-permissions.js";
import { scopedWindowsOperation, withWindowsPrivateHelper } from "./native-windows-helper.js";

export interface NativeState {
  createPrivate(relativePath: string, bytes: Uint8Array): Promise<void>;
  replacePrivate(relativePath: string, bytes: Uint8Array): Promise<void>;
}

/** A process may still own this instance: retain the marker for manual recovery. */
export class NativeStateRecoveryRequired extends Error {
  constructor(readonly brokerPid?: number, readonly guardianPid?: number) {
    super("Native state recovery is required; process cleanup could not be confirmed");
    this.name = "NativeStateRecoveryRequired";
  }
}

const execute = promisify(execFile);
const MAX_BYTES = 1_048_576;
const failure = () => new Error("Native state operation failed");
type Stamp = { dev: bigint; ino: bigint };
const same = (a: Stamp, b: Stamp) => a.dev === b.dev && a.ino === b.ino;

// No cmdlets, module loading or interpolated paths/payload. Only the explicitly
// selected operation runs. CreateNew applies owner/DACL BEFORE accepting bytes.
const windowsScript = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$p = $env:PIPHI_STATE_PATH
if ($env:PIPHI_STATE_OPERATION -eq 'create') {
  $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
  $acl = [System.Security.AccessControl.FileSecurity]::new()
  $acl.SetOwner($sid)
  $acl.SetAccessRuleProtection($true, $false)
  $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow'))
  $stream = [System.IO.FileStream]::new($p, [System.IO.FileMode]::CreateNew,
    [System.Security.AccessControl.FileSystemRights]::FullControl,
    [System.IO.FileShare]::None, 4096, [System.IO.FileOptions]::WriteThrough, $acl)
  try {
    $actual = $stream.GetAccessControl()
    if ($actual.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or !$actual.AreAccessRulesProtected) {
      throw 'Private creation failed'
    }
    [Console]::OpenStandardInput().CopyTo($stream)
    $stream.Flush($true)
  } finally { $stream.Dispose() }
} elseif ($env:PIPHI_STATE_OPERATION -eq 'move') {
  [System.IO.File]::Move($p, $env:PIPHI_STATE_DESTINATION)
} elseif ($env:PIPHI_STATE_OPERATION -eq 'replace') {
  [System.IO.File]::Replace($p, $env:PIPHI_STATE_DESTINATION, [System.Management.Automation.Language.NullString]::Value, $false)
} else { throw 'Invalid state operation' }
[Console]::Out.WriteLine('ok')
`;

async function windowsOperation(operation: "create" | "move" | "replace", path: string, bytes?: Buffer, destination = ""): Promise<void> {
  const scoped = scopedWindowsOperation(operation, path, destination, bytes);
  if (scoped) { await scoped; return; }
  const environment = windowsPermissionEnvironment();
  const task = execute(join(environment.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
    Buffer.from(windowsScript, "utf16le").toString("base64"),
  ], {
    shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 4096,
    env: { ...environment, PIPHI_STATE_OPERATION: operation, PIPHI_STATE_PATH: path, PIPHI_STATE_DESTINATION: destination },
  });
  // On CreateNew collision the child can exit before consuming the pipe.
  task.child.stdin?.on("error", () => {});
  task.child.stdin?.end(bytes);
  const { stdout } = await task;
  if (stdout.trim() !== "ok") throw failure();
}

async function stamp(path: string): Promise<Stamp> {
  const info = await lstat(path, { bigint: true });
  if (!info.isFile() || info.isSymbolicLink() || info.nlink !== 1n || info.ino === 0n) throw failure();
  return info;
}

async function createPrivateFile(path: string, bytes: Buffer): Promise<Stamp> {
  if (process.platform === "win32") {
    await windowsOperation("create", path, bytes);
    return stamp(path);
  }
  const handle = await open(path, "wx", 0o600);
  try {
    const info = await handle.stat({ bigint: true });
    if (!info.isFile() || info.nlink !== 1n || info.uid !== BigInt(process.getuid!()) || (info.mode & 0o7777n) !== 0o600n) throw failure();
    await handle.writeFile(bytes);
    await handle.sync();
    if (!same(info, await stamp(path))) throw failure();
    return info;
  } finally {
    await handle.close();
  }
}

async function syncDirectory(path: string): Promise<void> {
  // Windows file Flush(true) is not claimed to flush directory metadata.
  if (process.platform !== "darwin") return;
  const handle = await open(path, "r");
  try { await handle.sync(); } finally { await handle.close(); }
}

/**
 * Cooperative per-instance ownership, not a same-user/admin mutation sandbox.
 * No stale/PID takeover: crashes or ambiguous helper failures leave private
 * remnants for separately governed recovery. Never call this on real state
 * until a launcher/admission path has been independently reviewed.
 */
export async function withNativeState<T>(plan: NativeBrokerPlan, action: (state: NativeState) => Promise<T>): Promise<T> {
  return withWindowsPrivateHelper(plan.stateRoot, () => withNativeStateScope(plan, action));
}

async function withNativeStateScope<T>(plan: NativeBrokerPlan, action: (state: NativeState) => Promise<T>): Promise<T> {
  let lease: { path: string; bytes: Buffer; identity: Stamp; root: Stamp } | undefined;
  let accepting = true;
  let queue: Promise<void> = Promise.resolve();
  let callbackError: { value: unknown } | undefined;
  try {
    if (!plan || process.platform !== plan.platform || !["win32", "darwin"].includes(process.platform)) throw failure();
    const root = nativeAbsolutePath(plan.stateRoot, plan.platform);
    if (plan.configDir !== join(root, "config") || plan.dataDir !== join(root, "data") || plan.secretsDir !== join(root, "secrets")) throw failure();
    await inspectNativeState(plan);
    const rootIdentity = await lstat(root, { bigint: true });
    const path = join(root, ".piphi-owner.lock");
    if (plan.ownershipToken !== undefined && !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(plan.ownershipToken)) throw failure();
    const bytes = Buffer.from(JSON.stringify({ schemaVersion: 1, token: plan.ownershipToken ?? randomUUID() }) + "\n");
    const identity = await createPrivateFile(path, bytes);
    lease = { path, bytes, identity, root: rootIdentity };
    await syncDirectory(root);
    await inspectNativeState(plan);

    const checkLease = async () => {
      if (!lease || !same(lease.root, await lstat(root, { bigint: true })) || !same(lease.identity, await stamp(lease.path))) throw failure();
      const info = await lstat(lease.path);
      if (info.size !== lease.bytes.length || !(await readFile(lease.path)).equals(lease.bytes)
        || !same(lease.identity, await stamp(lease.path))) throw failure();
    };
    const destination = (name: string) => {
      if (typeof name !== "string" || name.includes("\\") || !/^(config|data)\/[^/]/.test(name)
        || name.split("/").some(part => !part || part === "." || part === "..")) throw failure();
      const target = nativeAbsolutePath(join(root, ...name.split("/")), plan.platform);
      if (!nativePathWithin(root, target, plan.platform) || relative(root, target).split(sep)[0] !== name.split("/")[0]) throw failure();
      return target;
    };
    const enqueue = (name: string, value: Uint8Array, replace: boolean): Promise<void> => {
      // Copy caller-owned bytes before yielding, never after an async preflight.
      let target: string;
      let payload: Buffer;
      try {
        if (!accepting || !(value instanceof Uint8Array) || value.byteLength > MAX_BYTES) throw failure();
        target = destination(name);
        payload = Buffer.from(value);
      } catch {
        return Promise.reject(failure());
      }
      const operation = queue.then(async () => {
        await checkLease();
        await inspectNativeState(plan);
        const parent = await lstat(dirname(target), { bigint: true });
        if (!parent.isDirectory() || parent.isSymbolicLink()) throw failure();
        const existing = await lstat(target).catch((error: NodeJS.ErrnoException) => {
          if (error.code === "ENOENT") return null;
          throw error;
        });
        if (existing && (!replace || !existing.isFile() || existing.isSymbolicLink() || existing.nlink !== 1)) throw failure();
        const temporary = join(dirname(target), `.piphi-write-${randomUUID()}.tmp`);
        let created: Stamp | undefined;
        try {
          created = await createPrivateFile(temporary, payload);
          await checkLease();
          await inspectNativeState(plan);
          if (!same(parent, await lstat(dirname(target), { bigint: true })) || !same(created, await stamp(temporary))) throw failure();
          // Private temporary is complete and flushed before publishing a name.
          if (process.platform === "win32") await windowsOperation(existing ? "replace" : "move", temporary, undefined, target);
          else if (replace && existing) await rename(temporary, target);
          else {
            // Exclusive publication without rename's overwrite behavior.
            await link(temporary, target);
            await unlink(temporary);
          }
          created = undefined;
          await syncDirectory(dirname(target));
          await inspectNativeState(plan);
        } finally {
          payload.fill(0);
          // Only clean an exact successful creation still at its original name.
          // Ambiguous/partial helper failures intentionally leave a remnant.
          if (created) {
            const current = await lstat(temporary, { bigint: true }).catch(() => null);
            if (current && current.isFile() && current.nlink === 1n && same(created, current)) await unlink(temporary);
          }
        }
      }).catch(() => { throw failure(); });
      // Attach a rejection handler immediately, including for unawaited calls.
      queue = operation.catch(() => {});
      return operation;
    };
    let result: T;
    try {
      result = await action(Object.freeze({
        createPrivate: (name: string, bytes: Uint8Array) => enqueue(name, bytes, false),
        replacePrivate: (name: string, bytes: Uint8Array) => enqueue(name, bytes, true),
      }));
    } catch (error) {
      callbackError = { value: error };
      throw error;
    } finally {
      accepting = false;
      await queue;
    }
    await checkLease();
    return result;
  } catch (error) {
    // Only our filesystem/helper errors are redacted. Do not hide assertions
    // or application errors raised by the caller's own callback.
    if (callbackError && error === callbackError.value) throw error;
    throw failure();
  } finally {
    accepting = false;
    await queue;
    if (lease && !(callbackError?.value instanceof NativeStateRecoveryRequired)) {
      try {
        if (!same(lease.root, await lstat(plan.stateRoot, { bigint: true }))
          || !same(lease.identity, await stamp(lease.path))
          || (await lstat(lease.path)).size !== lease.bytes.length
          || !(await readFile(lease.path)).equals(lease.bytes)) throw failure();
        await unlink(lease.path);
        await syncDirectory(plan.stateRoot);
      } catch {
        // Do not remove a foreign/replaced/malformed lease.
        throw failure();
      }
    }
  }
}
