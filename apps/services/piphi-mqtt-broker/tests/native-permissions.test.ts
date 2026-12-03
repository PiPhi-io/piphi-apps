import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { chmod, link, mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

import { loadNativeBrokerConfig, type NativeBrokerPlan } from "../src/native-config.js";
import { inspectNativeState, windowsPermissionEnvironment } from "../src/native-permissions.js";

const execute = promisify(execFile);

async function finishFixtureOwnership(root: string): Promise<void> {
  // Only the six known entries in this freshly created disposable fixture.
  // Elevated Windows runners can choose a group as the default child owner.
  // Do not weaken the production per-user-owner rule to accommodate that.
  const script = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$root = $env:PIPHI_FIXTURE_ROOT
$relative = @('', 'config', 'data', 'secrets', 'config\\identity', 'secrets\\password')
$values = @(foreach ($name in $relative) {
  $p = if ($name) { [System.IO.Path]::Combine($root, $name) } else { $root }
  $a = if ([System.IO.Directory]::Exists($p)) { [System.IO.Directory]::GetAccessControl($p) } else { [System.IO.File]::GetAccessControl($p) }
  $a.SetOwner($sid)
  if ([System.IO.Directory]::Exists($p)) {
    [System.IO.Directory]::SetAccessControl($p, $a)
    $a = [System.IO.Directory]::GetAccessControl($p)
  } else {
    [System.IO.File]::SetAccessControl($p, $a)
    $a = [System.IO.File]::GetAccessControl($p)
  }
  if ($a.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -eq $sid.Value) { 'true' } else { 'false' }
})
[Console]::Out.WriteLine('[' + ($values -join ',') + ']')
`;
  const task = execute(join(process.env.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64"),
  ], {
    shell: false, windowsHide: true, timeout: 10_000, maxBuffer: 4096,
    env: { ...windowsPermissionEnvironment(), PIPHI_FIXTURE_ROOT: root },
  });
  task.child.stdin?.end();
  const { stdout } = await task;
  const ownerMatches: unknown = JSON.parse(stdout.trim());
  assert.deepEqual(ownerMatches, [true, true, true, true, true, true],
    "Disposable fixture entries must be explicitly owned by the current user");
}

async function setFixtureAcl(root: string, broadFile?: string): Promise<void> {
  // Changes only the disposable fixture created by this test, never real home,
  // project, account or system permissions. Production inspection is read-only.
  const script = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
[Console]::Out.WriteLine('fixture:started')
# A fixture-only transport regression: helpers have no stdin protocol and must
# deliver EOF, rather than leaving a redirected host waiting for input.
$null = [Console]::In.ReadToEnd()
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
if (!$env:PIPHI_FIXTURE_FILE) {
  $acl = [System.Security.AccessControl.DirectorySecurity]::new()
  $acl.SetOwner($sid)
  $acl.SetAccessRuleProtection($true, $false)
  $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
    $sid, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')
  $acl.AddAccessRule($rule)
  [Console]::Out.WriteLine('fixture:before-root-dacl')
  [System.IO.Directory]::SetAccessControl($env:PIPHI_FIXTURE_ROOT, $acl)
  [Console]::Out.WriteLine('fixture:after-root-dacl')
}
if ($env:PIPHI_FIXTURE_FILE) {
  $fileAcl = [System.IO.File]::GetAccessControl($env:PIPHI_FIXTURE_FILE)
  $everyone = [System.Security.Principal.SecurityIdentifier]::new('S-1-1-0')
  $fileAcl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($everyone, 'Read', 'Allow'))
  [System.IO.File]::SetAccessControl($env:PIPHI_FIXTURE_FILE, $fileAcl)
}
`;
  const provisioning = execute(join(process.env.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64"),
  ], {
    shell: false, windowsHide: true, timeout: 10_000,
    env: { ...windowsPermissionEnvironment(), PIPHI_FIXTURE_ROOT: root, PIPHI_FIXTURE_FILE: broadFile ?? "" },
  });
  provisioning.child.stdin?.end();
  await provisioning;
}

async function fixture(): Promise<{ root: string; plan: NativeBrokerPlan; secret: string }> {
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
    if (process.platform === "win32") await finishFixtureOwnership(root);
    return { root, plan, secret };
  } catch (error) {
    await rm(root, { recursive: true, force: true });
    throw error;
  }
}

test("actual host permission inspection accepts only private preprovisioned state", async () => {
  if (process.platform !== "win32" && process.platform !== "darwin") {
    const plan = loadNativeBrokerConfig({ platform: "darwin", stateRoot: "/not-a-real-fixture" }, {
      MQTT_AUTH_POLICY_FILE: "/not-a-real-fixture/secrets/policy", MQTT_ALLOW_PLAINTEXT: "true",
    });
    await assert.rejects(inspectNativeState(plan), /actual target OS/);
    return;
  }
  const { root, plan, secret } = await fixture();
  try {
    const before = await readFile(secret);
    assert.equal((await inspectNativeState(plan)).checkedEntries, 6);
    assert.deepEqual(await readFile(secret), before);
    if (process.platform === "darwin") {
      await execute("/bin/chmod", ["+a", "everyone allow read", secret], { shell: false });
      await assert.rejects(inspectNativeState(plan), /macOS ACL inspection failed/);
      await execute("/bin/chmod", ["-N", secret], { shell: false });
    }
    if (process.platform === "win32") await setFixtureAcl(root, secret);
    else await chmod(secret, 0o640);
    await assert.rejects(inspectNativeState(plan), /not private|ACL inspection failed/);
    // Inspection never repairs permissions or rewrites the secret.
    assert.deepEqual(await readFile(secret), before);
    await assert.rejects(inspectNativeState(plan), /not private|ACL inspection failed/);
    await rm(secret);
    await assert.rejects(inspectNativeState(plan), error => error instanceof Error
      && error.message === "Native state filesystem inspection failed"
      && !error.message.includes(secret));
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("actual host inspection rejects state aliases without following them", async () => {
  if (process.platform !== "win32" && process.platform !== "darwin") return;
  const { root, plan, secret } = await fixture();
  const outside = await realpath(await mkdtemp(join(tmpdir(), "piphi-mqtt-outside-")));
  try {
    await link(secret, join(plan.secretsDir, "alias"));
    await assert.rejects(inspectNativeState(plan), /alias or special file/);
    await rm(join(plan.secretsDir, "alias"));
    await symlink(outside, join(plan.dataDir, "escape"), process.platform === "win32" ? "junction" : "dir");
    await assert.rejects(inspectNativeState(plan), /alias or special file|ACL inspection failed/);
    // Outside directories are never enumerated or changed.
    assert.deepEqual(await readFile(secret, "utf8"), "synthetic-fixture-only\n");
  } finally {
    await rm(root, { recursive: true, force: true });
    await rm(outside, { recursive: true, force: true });
  }
});
