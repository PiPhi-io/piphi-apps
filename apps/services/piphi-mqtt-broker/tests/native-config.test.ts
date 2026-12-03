import test from "node:test";
import assert from "node:assert/strict";

import { loadBrokerConfig } from "../src/config.js";
import { loadNativeBrokerConfig, nativeAbsolutePath, nativePathWithin, renderNativeBrokerConfig } from "../src/native-config.js";
import { assertPrivatePosixMode, assertPrivateWindowsAcl, inspectNativeState, windowsPermissionEnvironment } from "../src/native-permissions.js";

const roots = { win32: "C:\\Users\\Owner\\PiPhi Home\\mqtt", darwin: "/Users/owner/Library/Application Support/PiPhi/mqtt" } as const;
function inputs(platform: "win32" | "darwin"): NodeJS.ProcessEnv {
  const root = roots[platform].replaceAll("\\", "/");
  return {
    MQTT_USERNAME: "fixture", MQTT_PASSWORD_SECRET_FILE: `${root}/secrets/password`,
    MQTT_TLS_ENABLED: "true", MQTT_TLS_CERT_FILE: `${root}/secrets/server.crt`,
    MQTT_TLS_KEY_FILE: `${root}/secrets/server.key`,
  };
}
const sid = "S-1-5-21-1-2-3-1000";
const privateAcl = () => ({
  owner: sid, currentUser: sid, protected: true, reparse: false,
  rules: [
    { sid, allow: true, rights: 0x1f01ff },
    { sid: "S-1-5-18", allow: true, rights: 0x1f01ff },
    { sid: "S-1-5-32-544", allow: true, rights: 0x1f01ff },
  ],
});

for (const platform of ["win32", "darwin"] as const) {
  test(`${platform}: native planning preserves auth/resource policy and confines all paths`, () => {
    const plan = loadNativeBrokerConfig({ platform, stateRoot: roots[platform] }, { ...inputs(platform), PORT: "43127" });
    assert.equal(plan.config.host, "127.0.0.1");
    assert.equal(plan.config.port, 43127);
    assert.equal(plan.config.allowAnonymous, false);
    assert.equal(plan.config.maxQueuedBytes, 16_777_216);
    assert.equal(plan.config.minimumFreeBytes, 67_108_864);
    assert.equal(plan.config.password, null);
    assert.ok(Object.isFrozen(plan));
    assert.ok(Object.isFrozen(plan.config));
    for (const path of [
      plan.config.identityRoot, plan.config.identityCandidateDir, plan.config.persistenceLocation,
      plan.config.passwordFile, plan.config.aclFile, plan.config.configOutputPath,
      plan.config.readinessStatePath, plan.config.tlsKeyFile!,
    ]) assert.ok(nativePathWithin(plan.stateRoot, path, platform), path);
    const text = renderNativeBrokerConfig(plan);
    assert.match(text, /listener 43127 127.0.0.1/);
    assert.match(text, /allow_anonymous false/);
    assert.match(text, /tls_version tlsv1.2/);
    assert.ok(text.includes(`keyfile ${plan.config.tlsKeyFile}\n`));
    assert.ok(text.includes("Application Support") || text.includes("PiPhi Home"));
    assert.doesNotMatch(text, /\/mosquitto\/|\/run\/secrets\/|password fixture/);
  });

  test(`${platform}: host binding must be explicit, literal and separately authorized`, () => {
    const options = { platform, stateRoot: roots[platform] };
    assert.equal(loadNativeBrokerConfig(options, { ...inputs(platform), MQTT_HOST: "::1" }).config.host, "::1");
    for (const MQTT_HOST of ["0.0.0.0", "::", "192.168.1.7", "localhost", "127.0.0.1\nallow_anonymous true"]) {
      assert.throws(() => loadNativeBrokerConfig(options, { ...inputs(platform), MQTT_HOST }));
    }
    assert.equal(loadNativeBrokerConfig({ ...options, allowLanBinding: true }, {
      ...inputs(platform), MQTT_HOST: "192.168.1.7",
    }).config.host, "192.168.1.7");
    assert.throws(() => loadNativeBrokerConfig({ ...options, allowLanBinding: true }, {
      ...inputs(platform), MQTT_HOST: "attacker.invalid",
    }), /literal IP/);
  });

  test(`${platform}: native credentials and TLS fail closed without echoing secrets`, () => {
    const options = { platform, stateRoot: roots[platform] };
    assert.throws(() => loadNativeBrokerConfig(options, {
      ...inputs(platform), MQTT_PASSWORD: "not-for-errors",
    }), error => error instanceof Error && !error.message.includes("not-for-errors"));
    assert.throws(() => loadNativeBrokerConfig(options, { ...inputs(platform), MQTT_ALLOW_ANONYMOUS: "true" }), /Anonymous/);
    assert.throws(() => loadNativeBrokerConfig(options, { ...inputs(platform), MQTT_TLS_ENABLED: "false" }), /Plaintext/);
    assert.throws(() => loadNativeBrokerConfig(options, { ...inputs(platform), MQTT_TLS_KEY_FILE: undefined }), /TLS_KEY_FILE/);
    assert.throws(() => loadNativeBrokerConfig(options, { ...inputs(platform), MQTT_TLS_REQUIRE_CLIENT_CERTIFICATE: "true" }), /TLS_CA_FILE/);
  });

  test(`${platform}: outputs cannot be relocated and input confinement is component-aware`, () => {
    const options = { platform, stateRoot: roots[platform] };
    for (const name of ["MQTT_CONFIG_OUTPUT", "MQTT_IDENTITY_ROOT", "MQTT_PERSISTENCE_LOCATION", "MQTT_READINESS_STATE_PATH", "MQTT_IDENTITY_CANDIDATE_DIR"]) {
      assert.throws(() => loadNativeBrokerConfig(options, { ...inputs(platform), [name]: "anywhere" }), /managed/);
    }
    for (const tail of ["/secrets-escape/password", "/data/password", "/secrets/../password", "/secrets/password\nallow_anonymous true"]) {
      assert.throws(() => loadNativeBrokerConfig(options, {
        ...inputs(platform), MQTT_PASSWORD_SECRET_FILE: roots[platform].replaceAll("\\", "/") + tail,
      }));
    }
  });
}

test("native path parser rejects UNC, devices, alternate streams, traversal and aliases", () => {
  for (const value of [
    "C:relative", "C:\\", "\\\\server\\share\\state", "\\\\?\\C:\\state", "\\\\.\\pipe\\state",
    "C:\\state\\..\\outside", "C:\\state\\file:secret", "C:\\state\\CON", "C:\\state\\a.",
    "C:\\state\\a ", "C:\\state\\\\child", "C:\\state\\a#b", "C:\\state\\a\"b", "C:\\state\\a\tb",
  ]) assert.throws(() => nativeAbsolutePath(value, "win32"), value);
  for (const value of ["/", "//Users/owner/state", "relative", "/Users/../outside", "/Users//state", "/Users/state/.", "/Users/state\\file", "/Users/state\ninjection"]) {
    assert.throws(() => nativeAbsolutePath(value, "darwin"), value);
  }
  assert.equal(nativePathWithin("C:\\State", "c:\\STATE\\secrets\\password", "win32"), true);
  assert.equal(nativePathWithin("/State", "/state/password", "darwin"), false);
  assert.equal(nativePathWithin("/State", "/State-escape/password", "darwin"), false);
});

test("container defaults and Linux secret confinement remain unchanged", () => {
  const config = loadBrokerConfig({ MQTT_USERNAME: "fixture", MQTT_PASSWORD: "fixture-only", MQTT_ALLOW_PLAINTEXT: "true" });
  assert.equal(config.host, "0.0.0.0");
  assert.equal(config.identityRoot, "/mosquitto/config/identity");
  assert.equal(config.persistenceLocation, "/mosquitto/data/");
  assert.throws(() => loadBrokerConfig({
    MQTT_USERNAME: "fixture", MQTT_PASSWORD_SECRET_FILE: "C:/state/password", MQTT_ALLOW_PLAINTEXT: "true",
  }), /Invalid MQTT_PASSWORD_SECRET_FILE/);
});

test("Windows private ACL requires an owned protected root and only trusted allow principals", () => {
  assert.doesNotThrow(() => assertPrivateWindowsAcl(privateAcl(), true));
  assert.doesNotThrow(() => assertPrivateWindowsAcl({ ...privateAcl(), protected: false }, false));
  for (const change of [
    { owner: "S-1-5-18" }, { currentUser: "S-1-5-18", owner: "S-1-5-18" },
    { protected: false }, { reparse: true }, { rules: [] },
    { rules: [{ sid, allow: true, rights: 1 }] },
    { rules: [...privateAcl().rules, { sid: "S-1-1-0", allow: true, rights: 1 }] },
    { rules: [...privateAcl().rules, { sid: "S-1-5-32-545", allow: true, rights: 0x1f01ff }] },
    { rules: [{ sid, allow: true, rights: Number.NaN }] },
  ]) assert.throws(() => assertPrivateWindowsAcl({ ...privateAcl(), ...change }, true));
});

test("POSIX state requires owner-only modes, exact owner and unaliased files", () => {
  assert.doesNotThrow(() => assertPrivatePosixMode({ uid: 501, mode: 0o40700, nlink: 3 }, 501, true));
  assert.doesNotThrow(() => assertPrivatePosixMode({ uid: 501, mode: 0o100600, nlink: 1 }, 501, false));
  for (const value of [
    { uid: 502, mode: 0o600, nlink: 1 }, { uid: 501, mode: 0o640, nlink: 1 },
    { uid: 501, mode: 0o600, nlink: 2 }, { uid: 501, mode: 0o4600, nlink: 1 },
  ]) assert.throws(() => assertPrivatePosixMode(value, 501, false));
});

test("cross-OS permission inspection cannot become a fixture-based compatibility claim", async () => {
  const platform = process.platform === "win32" ? "darwin" : "win32";
  const plan = loadNativeBrokerConfig({ platform, stateRoot: roots[platform] }, inputs(platform));
  await assert.rejects(inspectNativeState(plan), /actual target OS/);
});

test("Windows utility receives OS startup context, never broker secrets or caller command paths", () => {
  const environment = windowsPermissionEnvironment({
    SystemRoot: "C:\\Windows", USERPROFILE: "C:\\Users\\Owner", TEMP: "C:\\Users\\Owner\\Temp",
    MQTT_PASSWORD: "not-for-children", PATH: "C:\\untrusted", PSModulePath: "C:\\untrusted-modules",
    NODE_OPTIONS: "--require attacker.js",
  });
  assert.equal(environment.USERPROFILE, "C:\\Users\\Owner");
  assert.equal(environment.TEMP, "C:\\Users\\Owner\\Temp");
  // The path module uses the real test host's separators; the executed helper
  // is Windows-only, while this allowlist test also runs on Linux/macOS.
  assert.ok(environment.PATH!.endsWith("System32"));
  assert.ok(environment.PSModulePath!.endsWith("Modules"));
  assert.equal(environment.MQTT_PASSWORD, undefined);
  assert.equal(environment.NODE_OPTIONS, undefined);
  assert.ok(!Object.values(environment).some(value => value?.includes("untrusted")));
  assert.throws(() => windowsPermissionEnvironment({ SystemRoot: "relative" }));
});
