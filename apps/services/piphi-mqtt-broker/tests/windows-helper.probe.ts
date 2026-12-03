/**
 * CI-only root-cause probe. No broker, permission writes, secrets or unbounded
 * retries. Prints fixed phase markers/statuses, never environment values.
 * This is not a passing qualification gate; the real tests run afterward.
 */
import { execFile } from "node:child_process";
import { join, win32 } from "node:path";
import { performance } from "node:perf_hooks";
import { promisify } from "node:util";

import { windowsPermissionEnvironment } from "../src/native-permissions.js";

if (process.platform !== "win32") throw new Error("Windows-only diagnostic");
const execute = promisify(execFile);
const windows = process.env.SystemRoot!;
const utility = join(windows, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
const script = `
$ErrorActionPreference = 'Stop'
Write-Output 'probe:entered'
[Console]::In.ReadToEnd() | Out-Null
Write-Output 'probe:stdin-closed'
[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value | Out-Null
Write-Output 'probe:identity'
Get-Acl -LiteralPath $env:PIPHI_PROBE_DIRECTORY | Out-Null
Write-Output 'probe:acl'
# Resolve fixture-only Set-Acl too; Get-Acl alone did not expose its load error.
Get-Command Set-Acl -ErrorAction Stop | Out-Null
Write-Output 'probe:fixture-command'
`;
const contexts: { name: string; env: NodeJS.ProcessEnv }[] = [
  { name: "inherited-control", env: { ...process.env } },
  { name: "current-minimal", env: { SystemRoot: windows, WINDIR: windows } },
  { name: "proposed-os-context", env: windowsPermissionEnvironment() },
  { name: "minimal-warm-confirmation", env: { SystemRoot: windows, WINDIR: windows } },
];
const moduleClasses = new Map([
  [win32.join(windows, "System32", "WindowsPowerShell", "v1.0", "Modules").toLowerCase(), "windows-system"],
  [win32.join(win32.parse(windows).root, "Program Files", "WindowsPowerShell", "Modules").toLowerCase(), "programfiles-windows-powershell"],
  [win32.join(win32.parse(windows).root, "Program Files", "PowerShell", "7", "Modules").toLowerCase(), "programfiles-powershell7"],
]);
const inheritedModuleKey = Object.keys(process.env).find(key => key.toLowerCase() === "psmodulepath");
const moduleEntries = (process.env[inheritedModuleKey ?? "PSModulePath"] ?? "")
  .split(";").filter(Boolean).map(value => ({
    value, category: moduleClasses.get(win32.normalize(value).toLowerCase()) ?? "other-not-approved",
  }));
console.log(JSON.stringify({ diagnostic: "module-path-classification", categories: moduleEntries.map(entry => entry.category) }));
const systemModules = moduleEntries.filter(entry => entry.category !== "other-not-approved");
if (systemModules.length) {
  contexts.push({
    name: "inherited-system-module-entries-only",
    env: { ...windowsPermissionEnvironment(), PSModulePath: systemModules.map(entry => entry.value).join(";") },
  });
  for (const entry of systemModules) {
    contexts.push({
      name: `single-module-entry-${entry.category}`,
      env: { ...windowsPermissionEnvironment(), PSModulePath: entry.value },
    });
  }
}
async function probe(name: string, environment: NodeJS.ProcessEnv): Promise<boolean> {
  const start = performance.now();
  let stdout = "";
  let status = "exited";
  try {
    const task = execute(utility, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
      Buffer.from(script, "utf16le").toString("base64"),
    ], {
      shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 64 * 1024,
      env: { ...environment, PIPHI_PROBE_DIRECTORY: process.cwd() },
    });
    task.child.stdin?.end();
    stdout = (await task).stdout;
  } catch (error) {
    const result = error as { killed?: boolean; stdout?: string };
    status = result.killed ? "timed-out" : "failed";
    stdout = result.stdout ?? "";
  }
  console.log(JSON.stringify({
    context: name, status, elapsedMs: Math.round(performance.now() - start),
    phases: stdout.match(/probe:(entered|stdin-closed|identity|acl|fixture-command)/g) ?? [],
  }));
  return status === "exited" && stdout.includes("probe:fixture-command");
}

const outcomes = [];
for (const context of contexts) outcomes.push(await probe(context.name, context.env));
// The previous hosted reduction isolated PSModulePath. Keep this fallback only
// if no approved-entry-only context explains the current host behavior.
if (outcomes[0] && !outcomes[2] && !outcomes[4]) {
  const base = windowsPermissionEnvironment();
  const canonical = (environment: NodeJS.ProcessEnv) => new Map(
    Object.entries(environment).filter((entry): entry is [string, string] => entry[1] !== undefined)
      .map(([key, value]) => [key.toLowerCase(), { key, value }]),
  );
  const inherited = canonical(process.env);
  const restricted = canonical(base);
  const differences = [...new Set([...inherited.keys(), ...restricted.keys()])]
    .filter(key => inherited.get(key)?.value !== restricted.get(key)?.value).sort();
  const overlay = (keys: string[]): NodeJS.ProcessEnv => {
    const result = { ...base };
    for (const key of keys) {
      for (const existing of Object.keys(result)) {
        if (existing.toLowerCase() === key) delete result[existing];
      }
      const original = inherited.get(key);
      if (original) result[original.key] = original.value;
    }
    return result;
  };
  // Check that the overlay reproduces the inherited control before reducing.
  // Values are never logged; this is a bounded diagnostic, not a fallback
  // policy for the production permission helper.
  if (await probe("full-overlay-control", overlay(differences))) {
    let required = differences;
    let partitions = 2;
    let budget = 20;
    while (required.length > 1 && budget > 0) {
      const width = Math.ceil(required.length / partitions);
      let reduced = false;
      for (let offset = 0; offset < required.length && budget > 0; offset += width) {
        const candidate = required.filter((_, index) => index < offset || index >= offset + width);
        budget--;
        if (await probe(`reduction-${20 - budget}`, overlay(candidate))) {
          required = candidate;
          partitions = Math.max(2, partitions - 1);
          reduced = true;
          break;
        }
      }
      if (!reduced) {
        if (partitions >= required.length) break;
        partitions = Math.min(required.length, partitions * 2);
      }
    }
    const confirmed = await probe("isolated-context-confirmation", overlay(required));
    const removalFails = required.length === 1
      ? !(await probe("isolated-context-removal", overlay([]))) : null;
    console.log(JSON.stringify({
      diagnostic: "environment-reduction", confirmed, removalFails,
      requiredInheritedKeys: required, probesRemaining: budget,
      productionPolicyChanged: false,
    }));
  }
}
