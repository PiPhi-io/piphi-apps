import { execFile } from "node:child_process";
import { lstat, readdir, realpath } from "node:fs/promises";
import { dirname, join, win32 } from "node:path";
import { promisify } from "node:util";

import { nativePathWithin, type NativeBrokerPlan } from "./native-config.js";
import { scopedWindowsOperation } from "./native-windows-helper.js";

const execute = promisify(execFile);
const MAX_ENTRIES = 4096;
const MAX_DEPTH = 32;
interface WindowsAclReceipt {
  owner: string;
  currentUser: string;
  protected: boolean;
  reparse: boolean;
  rules: { sid: string; allow: boolean; rights: number }[];
}

/**
 * Strict SID/mask policy, not a localized icacls text parser. Administrators and
 * LocalSystem remain trusted OS principals; no Users/Everyone/service-group
 * exception. The root must block inherited permissions; children may inherit
 * only allow ACEs for the same trusted principals.
 */
export function assertPrivateWindowsAcl(receipt: WindowsAclReceipt, isRoot: boolean): void {
  if (!receipt || typeof receipt.currentUser !== "string" || !/^S-1-(?:5-21|12-1)-\d+(?:-\d+)+$/.test(receipt.currentUser)
    || receipt.owner !== receipt.currentUser || typeof receipt.protected !== "boolean"
    || receipt.reparse !== false || (isRoot && !receipt.protected) || !Array.isArray(receipt.rules)
    || receipt.rules.length === 0 || receipt.rules.length > 128) {
    throw new Error("Native state Windows ACL is not private");
  }
  const trusted = new Set([receipt.currentUser, "S-1-5-18", "S-1-5-32-544"]);
  let ownerFullControl = false;
  for (const rule of receipt.rules) {
    if (!rule || typeof rule.sid !== "string" || typeof rule.allow !== "boolean"
      || !Number.isSafeInteger(rule.rights) || rule.rights < 0) throw new Error("Invalid native state ACL receipt");
    if (rule.allow && !trusted.has(rule.sid)) throw new Error("Native state Windows ACL grants another principal access");
    if (rule.allow && rule.sid === receipt.currentUser && (rule.rights & 0x1f01ff) === 0x1f01ff) ownerFullControl = true;
  }
  if (!ownerFullControl) throw new Error("Native state owner requires explicit full control");
}

// Fixed, read-only .NET inspection. The path is data in a child-only environment
// variable; it is never interpolated into PowerShell source or command text.
// No Set-Acl, chmod, service registration, or inherited permission repair.
const aclScript = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$p = $env:PIPHI_MQTT_PREFLIGHT_PATH
$attributes = [System.IO.File]::GetAttributes($p)
if (($attributes -band [System.IO.FileAttributes]::Directory) -ne 0) {
  $a = [System.IO.Directory]::GetAccessControl($p)
} else {
  $a = [System.IO.File]::GetAccessControl($p)
}
$sidType = [System.Security.Principal.SecurityIdentifier]
$owner = $a.GetOwner($sidType).Value
$current = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$rules = @(foreach ($rule in $a.GetAccessRules($true, $true, $sidType)) {
  $allow = if ($rule.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Allow) { 'true' } else { 'false' }
  $rights = ([int64]$rule.FileSystemRights).ToString([System.Globalization.CultureInfo]::InvariantCulture)
  '{"sid":"' + $rule.IdentityReference.Value + '","allow":' + $allow + ',"rights":' + $rights + '}'
})
$protected = if ($a.AreAccessRulesProtected) { 'true' } else { 'false' }
$reparse = if (($attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { 'true' } else { 'false' }
# All string fields come from SecurityIdentifier.Value (numeric SID grammar),
# never paths/account names. Numeric/boolean fields use invariant JSON tokens.
[Console]::Out.WriteLine('{"owner":"' + $owner + '","currentUser":"' + $current +
  '","protected":' + $protected + ',"reparse":' + $reparse + ',"rules":[' + ($rules -join ',') + ']}')
`;

export function windowsPermissionEnvironment(source: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
  const windows = source.SystemRoot;
  if (!windows || !/^[A-Za-z]:\\Windows$/i.test(windows)) throw new Error("Windows system utility location unavailable");
  return {
    SystemRoot: windows, WINDIR: windows,
    PATH: win32.join(windows, "System32"),
    // No cmdlets or module discovery: only language constructs and fixed .NET
    // Framework APIs in the anchored Windows PowerShell host.
    PSModulePath: "",
  };
}

async function windowsAcl(path: string, isRoot: boolean): Promise<void> {
  const scoped = scopedWindowsOperation("inspect", path);
  if (scoped) {
    assertPrivateWindowsAcl(await scoped as WindowsAclReceipt, isRoot);
    return;
  }
  // Anchor the OS utility, don't resolve "powershell" from a caller's PATH.
  const windows = process.env.SystemRoot;
  if (!windows || !/^[A-Za-z]:\\Windows$/i.test(windows)) throw new Error("Windows system utility location unavailable");
  const utility = join(windows, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
  try {
    const inspection = execute(utility, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
      Buffer.from(aclScript, "utf16le").toString("base64"),
    ], {
      shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 64 * 1024,
      env: { ...windowsPermissionEnvironment(), PIPHI_MQTT_PREFLIGHT_PATH: path },
    });
    // No input protocol: explicitly deliver EOF. A redirected PowerShell host
    // can otherwise wait on its open stdin pipe, particularly on CI runners.
    inspection.child.stdin?.end();
    const { stdout } = await inspection;
    assertPrivateWindowsAcl(JSON.parse(stdout.replace(/^\uFEFF/, "").trim()), isRoot);
  } catch {
    // execFile errors can include stderr and paths; do not leak secret names or
    // raw ACLs into public lifecycle/error logs.
    throw new Error("Native state Windows ACL inspection failed");
  }
}

async function macosAcl(path: string): Promise<void> {
  try {
    // ls -e prints an additional numbered line for each extended ACL entry.
    // Reject all extended ACLs rather than guessing allow/deny semantics from
    // localized display names. Extended attributes alone do not grant access.
    const { stdout } = await execute("/bin/ls", ["-lde", path], {
      shell: false, timeout: 10_000, maxBuffer: 64 * 1024,
      env: { LC_ALL: "C", PATH: "/usr/bin:/bin" },
    });
    const lines = stdout.trimEnd().split(/\r?\n/);
    if (lines.length !== 1 || !/^[d-][rwxStTs-]{9}[@ ]/.test(lines[0])) throw new Error("Extended ACL");
  } catch {
    throw new Error("Native state macOS ACL inspection failed");
  }
}

export function assertPrivatePosixMode(
  info: { uid: number; mode: number; nlink: number },
  ownerUid: number,
  directory: boolean,
): void {
  if (info.uid !== ownerUid || (info.mode & 0o7777) !== (directory ? 0o700 : 0o600)
    || (!directory && info.nlink !== 1)) throw new Error("Native state POSIX ownership or permissions are not private");
}

/**
 * Read-only candidate preflight. All state must already be provisioned by an
 * authorized host owner. This does not repair permissions or authorize a
 * broker launch. A launcher must repeat checks while holding exclusive state
 * ownership; this snapshot alone cannot prevent concurrent filesystem races.
 */
async function inspectState(plan: NativeBrokerPlan): Promise<{ checkedEntries: number }> {
  if (process.platform !== plan.platform) throw new Error("Native permission checks require the actual target OS");
  if (process.platform === "darwin" && (!process.getuid || process.getuid() === 0)) {
    throw new Error("Native broker state must belong to an unprivileged host user");
  }
  // Check every lexical ancestor before realpath so a junction/symlink is not
  // normalized away. Ancestors need not be private instance directories.
  for (let path = plan.stateRoot; ; path = dirname(path)) {
    const info = await lstat(path);
    if (info.isSymbolicLink() || !info.isDirectory()) throw new Error("Native state ancestor is not a direct directory");
    if (dirname(path) === path) break;
  }
  const resolvedRoot = await realpath(plan.stateRoot);
  const pathEqual = (a: string, b: string) => plan.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b;
  if (!pathEqual(resolvedRoot, plan.stateRoot)) throw new Error("Native state root is not canonical");
  let checkedEntries = 0;
  const visited = new Set<string>();
  const key = (path: string) => plan.platform === "win32" ? path.toLowerCase() : path;
  async function visit(path: string, depth: number): Promise<void> {
    if (++checkedEntries > MAX_ENTRIES || depth > MAX_DEPTH) throw new Error("Native state inspection budget exceeded");
    const info = await lstat(path);
    if (info.isSymbolicLink() || (!info.isDirectory() && !info.isFile()) || (info.isFile() && info.nlink !== 1)) {
      throw new Error("Native state contains an alias or special file");
    }
    const resolved = await realpath(path);
    if ((!pathEqual(resolvedRoot, resolved) && !nativePathWithin(resolvedRoot, resolved, plan.platform)) || !pathEqual(path, resolved)) {
      throw new Error("Native state resolves outside its direct instance paths");
    }
    if (plan.platform === "win32") await windowsAcl(path, depth === 0);
    else {
      assertPrivatePosixMode(info, process.getuid!(), info.isDirectory());
      await macosAcl(path);
    }
    visited.add(key(resolved));
    if (info.isDirectory()) {
      for (const name of await readdir(path)) await visit(join(path, name), depth + 1);
    }
  }
  await visit(plan.stateRoot, 0);
  for (const path of [plan.configDir, plan.dataDir, plan.secretsDir, join(plan.configDir, "identity")]) {
    const info = await lstat(path);
    if (!info.isDirectory()) throw new Error("Native state layout is incomplete");
  }
  for (const value of [
    plan.config.passwordSecretFile, plan.config.authPolicyFile, plan.config.tlsCaFile,
    plan.config.tlsCertFile, plan.config.tlsKeyFile, plan.config.healthTlsCertFile, plan.config.healthTlsKeyFile,
  ]) {
    if (value) {
      const resolved = await realpath(value);
      const secrets = await realpath(plan.secretsDir);
      if (!nativePathWithin(secrets, resolved, plan.platform) || !(await lstat(value)).isFile()
        || !visited.has(key(resolved))) throw new Error("Native secret input was not privately inspected");
    }
  }
  return { checkedEntries };
}

export async function inspectNativeState(plan: NativeBrokerPlan): Promise<{ checkedEntries: number }> {
  try {
    return await inspectState(plan);
  } catch (error) {
    // Node filesystem errors include the path by default. Retain our static
    // policy errors but never forward an OS error containing a secret filename.
    if (error instanceof Error && "code" in error) throw new Error("Native state filesystem inspection failed");
    throw error;
  }
}
