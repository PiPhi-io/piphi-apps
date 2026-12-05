import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { chmod, link, mkdtemp, readFile, realpath, rm, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

import { loadNativeBrokerConfig } from "../src/native-config.js";
import { inspectNativeState } from "../src/native-permissions.js";
import { nativeFixture as fixture, setFixtureAcl } from "./native-state-fixture.js";

const execute = promisify(execFile);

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
    assert.deepEqual(await readFile(secret, "utf8"), before.toString());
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
    assert.deepEqual(await readFile(secret, "utf8"), "synthetic-fixture-only\n");
  } finally {
    await rm(root, { recursive: true, force: true });
    await rm(outside, { recursive: true, force: true });
  }
});
