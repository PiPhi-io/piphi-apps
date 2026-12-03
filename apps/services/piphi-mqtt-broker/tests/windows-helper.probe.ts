/**
 * CI-only root-cause probe. No broker, permission writes, secrets or unbounded
 * retries. Prints fixed phase markers/statuses, never environment values.
 * This is not a passing qualification gate; the real tests run afterward.
 */
import { execFile } from "node:child_process";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { promisify } from "node:util";

import { windowsPermissionEnvironment } from "../src/native-permissions.js";

if (process.platform !== "win32") throw new Error("Windows-only diagnostic");
const execute = promisify(execFile);
const windows = process.env.SystemRoot!;
const utility = join(windows, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
const script = `
Write-Output 'probe:entered'
[Console]::In.ReadToEnd() | Out-Null
Write-Output 'probe:stdin-closed'
[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value | Out-Null
Write-Output 'probe:identity'
Get-Acl -LiteralPath $env:PIPHI_PROBE_DIRECTORY | Out-Null
Write-Output 'probe:acl'
`;
const contexts: { name: string; env: NodeJS.ProcessEnv }[] = [
  { name: "inherited-control", env: { ...process.env } },
  { name: "current-minimal", env: { SystemRoot: windows, WINDIR: windows } },
  { name: "proposed-os-context", env: windowsPermissionEnvironment() },
  { name: "minimal-warm-confirmation", env: { SystemRoot: windows, WINDIR: windows } },
];
for (const context of contexts) {
  const start = performance.now();
  let stdout = "";
  let status = "exited";
  try {
    const task = execute(utility, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
      Buffer.from(script, "utf16le").toString("base64"),
    ], {
      shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 64 * 1024,
      env: { ...context.env, PIPHI_PROBE_DIRECTORY: process.cwd() },
    });
    task.child.stdin?.end();
    stdout = (await task).stdout;
  } catch (error) {
    const result = error as { killed?: boolean; stdout?: string };
    status = result.killed ? "timed-out" : "failed";
    stdout = result.stdout ?? "";
  }
  console.log(JSON.stringify({
    context: context.name, status, elapsedMs: Math.round(performance.now() - start),
    phases: stdout.match(/probe:(entered|stdin-closed|identity|acl)/g) ?? [],
  }));
}
