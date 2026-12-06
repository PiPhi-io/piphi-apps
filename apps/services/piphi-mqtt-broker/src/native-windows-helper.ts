/** One bounded OS helper per private-state scope, not one PowerShell per file. */
import { AsyncLocalStorage } from "node:async_hooks";
import { spawn } from "node:child_process";
import { join } from "node:path";

type Operation = "inspect" | "create" | "move" | "replace";
type Call = (operation: Operation, path: string, destination?: string, bytes?: Buffer) => Promise<unknown>;
const scope = new AsyncLocalStorage<{ root: string; call: Call }>();
const script = `
$ErrorActionPreference='Stop'
$PSModuleAutoLoadingPreference='None'
[Console]::InputEncoding=[Text.UTF8Encoding]::new($false,$true)
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
[void][Reflection.Assembly]::Load('System.Web.Extensions, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35')
$json=[System.Web.Script.Serialization.JavaScriptSerializer]::new()
$json.MaxJsonLength=2097152
$root=[IO.Path]::GetFullPath($env:PIPHI_PRIVATE_ROOT)
function Confined($p) {
  $full=[IO.Path]::GetFullPath([string]$p)
  if ($full -ne $root -and !$full.StartsWith($root.TrimEnd('\\')+'\\',[StringComparison]::OrdinalIgnoreCase)) { throw 'Path' }
  return $full
}
while ($null -ne ($line=[Console]::ReadLine())) {
  try {
    if ($line.Length -gt 2097152) { throw 'Bound' }
    $r=$json.DeserializeObject($line)
    $p=Confined $r.path
    $v=$null
    switch ($r.operation) {
      'inspect' {
        $attributes=[IO.File]::GetAttributes($p)
        $a=if (($attributes -band [IO.FileAttributes]::Directory) -ne 0) {[IO.Directory]::GetAccessControl($p)} else {[IO.File]::GetAccessControl($p)}
        $sid=[System.Security.Principal.SecurityIdentifier]
        $rules=@(foreach ($rule in $a.GetAccessRules($true,$true,$sid)) {
          @{sid=$rule.IdentityReference.Value;allow=($rule.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow);rights=[int64]$rule.FileSystemRights}
        })
        $v=@{owner=$a.GetOwner($sid).Value;currentUser=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;protected=$a.AreAccessRulesProtected;reparse=(($attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0);rules=$rules}
      }
      'create' {
        $bytes=[Convert]::FromBase64String($r.bytes)
        if ($bytes.Length -gt 1048576) { throw 'Bound' }
        $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl=[Security.AccessControl.FileSecurity]::new()
        $acl.SetOwner($sid)
        $acl.SetAccessRuleProtection($true,$false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','Allow'))
        $stream=[IO.FileStream]::new($p,[IO.FileMode]::CreateNew,[Security.AccessControl.FileSystemRights]::FullControl,[IO.FileShare]::None,4096,[IO.FileOptions]::WriteThrough,$acl)
        try { $stream.Write($bytes,0,$bytes.Length);$stream.Flush($true) } finally { $stream.Dispose();[Array]::Clear($bytes,0,$bytes.Length) }
      }
      'move' { [IO.File]::Move($p,(Confined $r.destination)) }
      'replace' { [IO.File]::Replace($p,(Confined $r.destination),[System.Management.Automation.Language.NullString]::Value,$false) }
      default { throw 'Operation' }
    }
    [Console]::Out.WriteLine($json.Serialize(@{ok=$true;value=$v}))
  } catch { [Console]::Out.WriteLine('{"ok":false}') }
}
`;

export function scopedWindowsOperation(operation: Operation, path: string, destination = "", bytes?: Buffer): Promise<unknown> | undefined {
  return scope.getStore()?.call(operation, path, destination, bytes);
}

export async function withWindowsPrivateHelper<T>(root: string, action: () => Promise<T>): Promise<T> {
  if (process.platform !== "win32" || scope.getStore()?.root === root) return action();
  const windows = process.env.SystemRoot;
  if (!windows || !/^[A-Za-z]:\\Windows$/i.test(windows)) throw new Error("Private helper unavailable");
  const child = spawn(join(windows, "System32/WindowsPowerShell/v1.0/powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64"),
  ], {
    windowsHide: true, shell: false, stdio: ["pipe", "pipe", "ignore"],
    env: { SystemRoot: windows, WINDIR: windows, PATH: join(windows, "System32"), PSModulePath: "", PIPHI_PRIVATE_ROOT: root },
  });
  let pending: { resolve(value: unknown): void; reject(error: Error): void } | undefined;
  let output = "";
  let failed = false;
  const fail = () => {
    failed = true;
    pending?.reject(new Error("Private helper failed"));
    pending = undefined;
  };
  const exited = new Promise<void>(resolve => {
    child.once("exit", () => { fail(); resolve(); });
    child.once("error", () => { fail(); resolve(); });
  });
  child.stdin.on("error", fail);
  child.stdout.on("data", chunk => {
    output += chunk.toString("utf8");
    if (output.length > 2_097_152) { fail(); child.kill(); return; }
    const newline = output.indexOf("\n");
    if (newline < 0) return;
    try {
      const response = JSON.parse(output.slice(0, newline));
      output = output.slice(newline + 1);
      if (!pending || typeof response.ok !== "boolean" || output.trim()) throw new Error();
      if (response.ok) pending.resolve(response.value);
      else pending.reject(new Error("Private helper operation failed"));
      pending = undefined;
    } catch { fail(); child.kill(); }
  });
  let queue: Promise<unknown> = Promise.resolve();
  const call: Call = (operation, path, destination, bytes) => {
    const task = queue.then(async () => {
      if (failed) throw new Error("Private helper failed");
      let timer: NodeJS.Timeout;
      try {
        return await new Promise<unknown>((resolve, reject) => {
          pending = { resolve, reject };
          timer = setTimeout(() => { fail(); child.kill(); }, 15_000);
          child.stdin.write(JSON.stringify({ operation, path, destination, bytes: bytes?.toString("base64") }) + "\n");
        });
      } finally { clearTimeout(timer!); }
    });
    queue = task.catch(() => {});
    return task;
  };
  try { return await scope.run({ root, call }, action); }
  finally {
    await queue;
    child.stdin.end();
    const timer = setTimeout(() => child.kill(), 3000);
    await exited;
    clearTimeout(timer);
  }
}
