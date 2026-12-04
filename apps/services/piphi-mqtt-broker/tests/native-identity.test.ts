import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { posix, win32 } from "node:path";
import { rm, writeFile } from "node:fs/promises";
import test from "node:test";

import { loadNativeBrokerConfig } from "../src/native-config.js";
import { encodeNativePasswordRow, loadNativeHealthCredentials, loadNativeIdentityMaterial, parseNativeIdentityPolicy } from "../src/native-identity.js";
import { renderIdentityAcl } from "../src/identity.js";
import { withNativeState } from "../src/native-state.js";
import { nativeFixture } from "./native-state-fixture.js";

for (const platform of ["win32", "darwin"] as const) {
  test(`${platform}: native policy retains principal isolation with confined secret paths`, () => {
    const path = platform === "win32" ? win32 : posix;
    const root = platform === "win32" ? "C:\\Fixture" : "/fixture";
    const secret = path.join(root, "secrets", "password");
    const plan = loadNativeBrokerConfig({ platform, stateRoot: root }, {
      MQTT_AUTH_POLICY_FILE: path.join(root, "secrets", "policy"), MQTT_ALLOW_PLAINTEXT: "true",
    });
    const document = {
      schema_version: 1,
      principals: [
        { username: "worker", namespace: "worker", password_secret_file: secret, read: ["piphi/worker/#"], write: ["piphi/worker/set"] },
        { username: "health", namespace: "_health", health: true, password_secret_file: secret, read: ["piphi/_health/#"], write: ["piphi/_health/#"] },
      ],
    };
    const raw = JSON.stringify(document);
    const parsed = parseNativeIdentityPolicy(raw, plan);
    assert.equal(parsed.sourceDigest, createHash("sha256").update(raw).digest("hex"));
    assert.equal(parsed.principals[0].passwordSecretFile, secret);
    assert.match(renderIdentityAcl(parsed), /user worker\ntopic deny \$SYS\/#/);
    assert.match(renderIdentityAcl(parsed), /topic read \$SYS\/broker\/uptime/);
    for (const mutation of [
      () => { document.principals[0].password_secret_file = path.join(root, "outside-marker"); },
      () => { document.principals[0].read = ["#"]; },
      () => { document.principals[0].username = "echo-marker\ninjection"; },
      () => { document.principals[1].health = false; },
    ]) {
      const original = structuredClone(document);
      mutation();
      assert.throws(() => parseNativeIdentityPolicy(JSON.stringify(document), plan), error =>
        error instanceof Error && error.message === "Native identity policy is invalid");
      Object.assign(document, original);
    }
  });
}

test("native password row matches an independent PBKDF2-SHA512 vector and production salts vary", async () => {
  const salt = Buffer.from(Array.from({ length: 12 }, (_, index) => index));
  const expected = "fixture:$7$210000$AAECAwQFBgcICQoL$TyP4VKVfHKsPZVkDRb9a9YsncGGSyX5JmDpI4h2WResx9UyL6F7pFeYHlhY1ys+CPYQ9lfTIfASgRP/UThh2qw==\n";
  assert.equal(await encodeNativePasswordRow("fixture", Buffer.from("fixture-password"), salt), expected);
  assert.notEqual(await encodeNativePasswordRow("fixture", Buffer.from("fixture-password")),
    await encodeNativePasswordRow("fixture", Buffer.from("fixture-password")));
  await assert.rejects(encodeNativePasswordRow("bad\nuser", Buffer.from("fixture-password")), /Native identity/);
});

test("native identity reads private file credentials without persisting plaintext or echoing malformed inputs", {
  skip: process.platform !== "win32" && process.platform !== "darwin",
}, async () => {
  const { root, plan, secret } = await nativeFixture();
  try {
    await withNativeState(plan, async () => {
      const material = await loadNativeIdentityMaterial(plan);
      assert.match(material.passwordFile.toString(), /^fixture:\$7\$210000\$/);
      assert.ok(!material.passwordFile.includes("synthetic-fixture-only"));
      assert.match(material.aclFile.toString(), /user fixture/);
      const health = await loadNativeHealthCredentials(plan);
      assert.equal(health.username, "fixture");
      assert.equal(health.password.toString(), "synthetic-fixture-only");
      assert.equal(health.topic, "piphi/_health/round-trip");
      health.password.fill(0);
      for (const bytes of [Buffer.from("echo-marker\nbroken"), Buffer.from([0xff]), Buffer.alloc(8193)]) {
        await writeFile(secret, bytes);
        await assert.rejects(loadNativeIdentityMaterial(plan), error =>
          error instanceof Error && error.message === "Native identity material is invalid");
      }
    });
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
