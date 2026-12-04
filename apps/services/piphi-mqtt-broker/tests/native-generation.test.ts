import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import test from "node:test";

import { loadNativeBrokerConfig } from "../src/native-config.js";
import { buildNativeGeneration, recoverNativeIdentityRecord, withNativeIdentityTransaction, type NativeIdentityTransaction } from "../src/native-generation.js";
import { nativeFixture } from "./native-state-fixture.js";
import { certificate, privateKey } from "./native-tls-fixture.js";

const firstId = "11111111-1111-4111-8111-111111111111";
const secondId = "22222222-2222-4222-8222-222222222222";
const identity = {
  passwordFile: Buffer.from("fixture:$7$210000$AAECAwQFBgcICQoL$TyP4VKVfHKsPZVkDRb9a9YsncGGSyX5JmDpI4h2WResx9UyL6F7pFeYHlhY1ys+CPYQ9lfTIfASgRP/UThh2qw==\n"),
  aclFile: Buffer.from("user fixture\ntopic read piphi/#\n"),
};

test("a TLS generation references only its own matched server and health material", () => {
  const root = "C:\\Fixture";
  const plan = loadNativeBrokerConfig({ platform: "win32", stateRoot: root }, {
    MQTT_USERNAME: "fixture", MQTT_PASSWORD_SECRET_FILE: `${root}\\secrets\\password`,
    MQTT_TLS_ENABLED: "true", MQTT_TLS_CERT_FILE: `${root}\\secrets\\cert`,
    MQTT_TLS_KEY_FILE: `${root}\\secrets\\key`, MQTT_TLS_CA_FILE: `${root}\\secrets\\ca`,
    MQTT_TLS_REQUIRE_CLIENT_CERTIFICATE: "true",
    MQTT_HEALTH_TLS_CERT_FILE: `${root}\\secrets\\health-cert`, MQTT_HEALTH_TLS_KEY_FILE: `${root}\\secrets\\health-key`,
  });
  const tls = {
    "ca.pem": Buffer.from(certificate), "server-cert.pem": Buffer.from(certificate), "server-key.pem": Buffer.from(privateKey),
    "health-cert.pem": Buffer.from(certificate), "health-key.pem": Buffer.from(privateKey),
  };
  const generation = buildNativeGeneration(plan, identity, tls, firstId);
  assert.equal(generation.id, firstId);
  assert.deepEqual(generation.files["server-key.pem"], Buffer.from(privateKey));
  const config = generation.files["broker.conf"].toString();
  assert.match(config, new RegExp(`generation-${firstId}\\.passwordfile`));
  assert.match(config, /require_certificate true/);
  assert.ok(!config.includes("/current/") && !config.includes("/secrets/"));
  const otherKey = generateKeyPairSync("ec", { namedCurve: "prime256v1" }).privateKey.export({ format: "pem", type: "pkcs8" });
  assert.throws(() => buildNativeGeneration(plan, identity, { ...tls, "server-key.pem": Buffer.from(otherKey) }, firstId), /Native generation/);
  assert.throws(() => buildNativeGeneration(plan, identity, { ...tls, "health-key.pem": Buffer.from(otherKey) }, firstId), /Native generation/);
});

test("pending transaction recovery selects only the previous complete generation", () => {
  const pending = JSON.stringify({ schemaVersion: 1, phase: "pending", token: firstId, previous: firstId, candidate: secondId });
  assert.deepEqual(JSON.parse(recoverNativeIdentityRecord(pending)), { schemaVersion: 1, phase: "committed", current: firstId });
  const initial = JSON.stringify({ schemaVersion: 1, phase: "pending", token: firstId, previous: null, candidate: secondId });
  assert.equal(JSON.parse(recoverNativeIdentityRecord(initial)).current, null);
  assert.throws(() => recoverNativeIdentityRecord(pending.replace(secondId, "../outside-marker")), /Native generation/);
});

test("private generations commit, roll back and reject tampered files without enabling a runtime", {
  skip: process.platform !== "win32" && process.platform !== "darwin",
}, async () => {
  const { root, plan } = await nativeFixture();
  let retained: NativeIdentityTransaction | undefined;
  try {
    const original = await withNativeIdentityTransaction(plan, async tx => {
      retained = tx;
      assert.equal(await tx.resolveCommitted(), null);
      const generation = await tx.prepare();
      await tx.activate(generation.id);
      await tx.commit();
      return generation;
    });
    await assert.rejects(retained!.commit(), /Native generation/);
    await withNativeIdentityTransaction(plan, async tx => {
      assert.equal((await tx.resolveCommitted())!.id, original.id);
      const candidate = await tx.prepare();
      assert.notEqual(candidate.id, original.id);
      await tx.activate(candidate.id);
      await tx.rollback();
      assert.equal((await tx.resolveCommitted())!.id, original.id);
    });
    const recordPath = join(plan.configDir, "identity", "state.json");
    const before = await readFile(recordPath);
    await writeFile(original.files.aclfile, "synthetic-tampered-acl");
    await assert.rejects(withNativeIdentityTransaction(plan, tx => tx.resolveCommitted()), /Native generation/);
    assert.deepEqual(await readFile(recordPath), before);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
