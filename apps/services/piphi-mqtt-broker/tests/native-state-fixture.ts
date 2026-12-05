// Shared disposable fixtures; never provision or repair real broker state.
// Kept independent of *.test.ts so importing it cannot register another suite.
import { execFile } from "node:child_process";
import { chmod, mkdir, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

import { loadNativeBrokerConfig, type NativeBrokerPlan } from "../src/native-config.js";
import { windowsPermissionEnvironment } from "../src/native-permissions.js";

const execute = promisify(execFile);

export async function setFixtureAcl(root: string, broadFile?: string): Promise<void> {
  const script = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$null = [Console]::In.ReadToEnd()
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
if (!$env:PIPHI_FIXTURE_FILE) {
  $acl = [System.Security.AccessControl.DirectorySecurity]::new()
  $acl.SetOwner($sid)
  $acl.SetAccessRuleProtection($true, $false)
  $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
    $sid, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
  [System.IO.Directory]::SetAccessControl($env:PIPHI_FIXTURE_ROOT, $acl)
} else {
  $acl = [System.IO.File]::GetAccessControl($env:PIPHI_FIXTURE_FILE)
  $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
    [System.Security.Principal.SecurityIdentifier]::new('S-1-1-0'), 'Read', 'Allow'))
  [System.IO.File]::SetAccessControl($env:PIPHI_FIXTURE_FILE, $acl)
}
`;
  await fixtureCommand(script, root, broadFile);
}

async function fixtureCommand(script: string, root: string, file = ""): Promise<void> {
  const task = execute(join(process.env.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64"),
  ], {
    shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 4096,
    env: { ...windowsPermissionEnvironment(), PIPHI_FIXTURE_ROOT: root, PIPHI_FIXTURE_FILE: file },
  });
  task.child.stdin?.end();
  await task;
}

export async function nativeFixture(): Promise<{ root: string; plan: NativeBrokerPlan; secret: string }> {
  const root = await realpath(await mkdtemp(join(tmpdir(), "piphi-mqtt-native-")));
  try {
    await chmod(root, 0o700);
    const secret = join(root, "secrets", "password");
    const plan = loadNativeBrokerConfig({ platform: process.platform as "win32" | "darwin", stateRoot: root }, {
      MQTT_USERNAME: "fixture", MQTT_PASSWORD_SECRET_FILE: secret, MQTT_ALLOW_PLAINTEXT: "true",
    });
    if (process.platform === "win32") await setFixtureAcl(root);
    for (const path of [plan.configDir, plan.dataDir, plan.secretsDir, join(plan.configDir, "identity")]) {
      await mkdir(path, { mode: 0o700 });
    }
    await writeFile(secret, "synthetic-fixture-only\n", { mode: 0o600, flag: "wx" });
    if (process.platform === "win32") await fixtureCommand(`
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
foreach ($name in @('', 'config', 'data', 'secrets', 'config\\identity', 'secrets\\password')) {
  $p = if ($name) { [System.IO.Path]::Combine($env:PIPHI_FIXTURE_ROOT, $name) } else { $env:PIPHI_FIXTURE_ROOT }
  $directory = [System.IO.Directory]::Exists($p)
  $acl = if ($directory) { [System.IO.Directory]::GetAccessControl($p) } else { [System.IO.File]::GetAccessControl($p) }
  $acl.SetOwner($sid)
  if ($directory) { [System.IO.Directory]::SetAccessControl($p, $acl) } else { [System.IO.File]::SetAccessControl($p, $acl) }
  $acl = if ($directory) { [System.IO.Directory]::GetAccessControl($p) } else { [System.IO.File]::GetAccessControl($p) }
  if ($acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -ne $sid.Value) { throw 'Fixture owner mismatch' }
}
`, root);
    return { root, plan, secret };
  } catch (error) {
    await rm(root, { recursive: true, force: true });
    throw error;
  }
}
