/**
 * CI-only, read-only probe of the module-free .NET boundary. Prints fixed
 * markers only. Real privacy qualification remains in native-permissions.test.
 */
import { execFile } from "node:child_process";
import { join } from "node:path";
import { promisify } from "node:util";

import { windowsPermissionEnvironment } from "../src/native-permissions.js";

if (process.platform !== "win32") throw new Error("Windows-only diagnostic");
const execute = promisify(execFile);
const script = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
[Console]::Out.WriteLine('probe:entered')
$null = [Console]::In.ReadToEnd()
[Console]::Out.WriteLine('probe:stdin-closed')
$null = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
[Console]::Out.WriteLine('probe:identity')
$acl = [System.IO.Directory]::GetAccessControl($env:PIPHI_PROBE_DIRECTORY)
$null = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
[Console]::Out.WriteLine('probe:acl')
`;
const task = execute(join(process.env.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
  "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
  Buffer.from(script, "utf16le").toString("base64"),
], {
  shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 64 * 1024,
  env: { ...windowsPermissionEnvironment(), PIPHI_PROBE_DIRECTORY: process.cwd() },
});
task.child.stdin?.end();
try {
  const { stdout } = await task;
  const phases = stdout.trim().split(/\r?\n/);
  if (phases.join(",") !== "probe:entered,probe:stdin-closed,probe:identity,probe:acl") {
    throw new Error("Unexpected probe response");
  }
  console.log(JSON.stringify({ context: "module-free-dotnet", status: "exited", phases }));
} catch {
  // Never surface child errors containing paths or raw ACL data.
  throw new Error("Module-free Windows ACL boundary probe failed");
}
