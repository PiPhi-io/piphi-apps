import assert from "node:assert/strict";
import { SerialPeer } from "./gps-fixture-helpers.js";
import { readFileSync } from "node:fs";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { deconfigureGPSDevice, GPS, setGPSTestHooksForTests } from "../lib/gps.js";
import { getActiveConfigs, resetRuntimeForTests } from "../lib/runtime.js";
import { restoreRuntimeConfigs } from "../lib/startup.js";

const row = {
  active: true,
  container_id: "3952e5d3-78b5-4443-9e94-c904bea2022b",
  integration_id: "191737e7-2f52-402e-a6e5-457a0cde256e",
  config_id: "e3ef9fc4-3648-438e-aac4-d06965cec185",
  config_data: { id: "discovery-id", device_id: "receiver", path: "/dev/ttyUSB1" },
};
const originalEnv = { ...process.env };
const managed = {
  PIPHI_RUNTIME_MODE: "managed",
  PIPHI_CONTAINER_ID: row.container_id,
  PIPHI_INTEGRATION_ID: row.integration_id,
  PIPHI_INTEGRATION_INTERNAL_TOKEN: "test-only",
  PIPHI_CORE_BASE_URL: "https://core.invalid",
};
const attempts: string[] = [];
let dir: string;

test.beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), "gps-authority-"));
  const path = join(dir, "configs.json");
  process.env = { ...originalEnv, ...managed, PIPHI_GPS_CONFIG_PATH: path };
  await writeFile(path, JSON.stringify([{ configId: "old", deviceId: "old", path: "/dev/ttyUSB2" }]));
  attempts.length = 0;
  setGPSTestHooksForTests({
    getGPSDevicePaths: async () => [],
    createSerialConnection(path) {
      attempts.push(path);
      return new SerialPeer();
    },
  });
});

test.afterEach(async () => {
  for (const gps of Object.values(GPS.gpsSerialPortMap)) await gps.deconfigure();
  setGPSTestHooksForTests(null);
  resetRuntimeForTests();
  await rm(dir, { recursive: true, force: true });
  process.env = { ...originalEnv };
});

for (const status of [200, 401, 403, 409, 503, 0]) {
  test(`managed startup never opens cached ports on ${status || "network failure"}`, async (t) => {
    t.mock.method(globalThis, "fetch", async () => {
      if (!status) throw new Error("offline");
      return Response.json(status === 200 ? [] : [row], { status });
    });
    await restoreRuntimeConfigs();
    assert.deepEqual(attempts, []);
    assert.deepEqual(getActiveConfigs(), []);
  });
}

test("only authenticated, active, owned Core rows open ports; discovery id cannot replace config id", async (t) => {
  const invalid = [
    { active: false }, { active: "true" }, { active: undefined },
    { container_id: "foreign" }, { integration_id: "foreign" },
    { config_id: undefined }, { config_id: "not-a-uuid" },
    { config_data: { container_id: "foreign" } },
    { config_data: { integration_id: "foreign" } },
    { config_data: { config_id: "foreign" } },
  ].map((override, i) => ({
    ...row, ...override,
    config_data: { path: `/dev/ttyUSB-invalid-${i}`, ...override.config_data },
  }));
  const requests: { url: URL; options: RequestInit }[] = [];
  t.mock.method(globalThis, "fetch", async (url: URL, options: RequestInit) => {
    requests.push({ url, options });
    return Response.json([null, ...invalid, row]);
  });
  await restoreRuntimeConfigs();
  assert.deepEqual(attempts, [row.config_data.path]);
  assert.equal(requests.length, 1);
  const { url, options } = requests[0]!;
  assert.equal(url.searchParams.get("container_id"), row.container_id);
  assert.equal(options.redirect, "error");
  const headers = new Headers(options.headers);
  assert.equal(headers.get("X-Container-Id"), row.container_id);
  assert.equal(headers.get("X-PiPhi-Integration-Token"), "test-only");
  assert.deepEqual(getActiveConfigs().map(({ configuredAt, ...config }) => config), [{
    configId: row.config_id, deviceId: "receiver", path: row.config_data.path,
    containerId: row.container_id, integrationId: row.integration_id, configName: row.config_data.path,
  }]);
});

for (const key of Object.keys(managed).filter((key) => key !== "PIPHI_RUNTIME_MODE")) {
  test(`managed startup without ${key} cannot authorize serial access`, async (t) => {
    delete process.env[key];
    t.mock.method(globalThis, "fetch", async () => Response.json([row]));
    await restoreRuntimeConfigs();
    assert.deepEqual(attempts, []);
  });
}

test("managed mode alone and partial legacy credentials both suppress local replay", async () => {
  for (const key of Object.keys(managed)) delete process.env[key];
  process.env.PIPHI_RUNTIME_MODE = "managed";
  await restoreRuntimeConfigs();
  delete process.env.PIPHI_RUNTIME_MODE;
  process.env.PIPHI_CONTAINER_ID = row.container_id;
  await restoreRuntimeConfigs();
  assert.deepEqual(attempts, []);
});

test("standalone startup restores local receivers without Core", async () => {
  for (const key of Object.keys(managed)) delete process.env[key];
  process.env.PIPHI_RUNTIME_MODE = "standalone";
  process.env.PIPHI_CORE_BASE_URL = managed.PIPHI_CORE_BASE_URL;
  await restoreRuntimeConfigs();
  assert.equal(getActiveConfigs()[0]?.path, "/dev/ttyUSB2");
});

test("legacy environment blocks managed restore before contacting Core", async (t) => {
  process.env.GPS_SIMULATION_MODE = "true";
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json([row]));
  await assert.rejects(restoreRuntimeConfigs(), /simulation/i);
  assert.equal(fetch.mock.callCount(), 0);
  assert.deepEqual(attempts, []);
});

for (const mode of ["managed", "standalone"]) {
  test(`${mode} restore isolates receiver failures and skips invalid rows before I/O`, async (t) => {
    const paths = ["COM1", "simulation://bad", "COM2", "COM3"];
    const snapshot = process.env.PIPHI_GPS_CONFIG_PATH!;
    const saved = JSON.stringify(paths.map((path) => ({ configId: path, deviceId: path, path })));
    if (mode === "managed") {
      t.mock.method(globalThis, "fetch", async () => Response.json(paths.map((path, index) => ({
        ...row, config_id: row.config_id.slice(0, -1) + index, config_data: { device_id: path, path },
      }))));
    } else {
      for (const key of Object.keys(managed)) delete process.env[key];
      await writeFile(snapshot, saved);
    }
    let duringRestore = "";
    setGPSTestHooksForTests({
      getGPSDevicePaths: async () => [],
      createSerialConnection(path) {
        attempts.push(path);
        if (path === "COM2") {
          duringRestore = readFileSync(snapshot, "utf8");
          throw new Error("receiver driver unavailable");
        }
        return new SerialPeer();
      },
    });
    try {
      const failure = await restoreRuntimeConfigs().catch((error: unknown) => error);
      if (mode === "standalone") assert.equal(duringRestore, saved);
      assert.equal(failure, undefined);
      assert.deepEqual(attempts, ["COM1", "COM2", "COM3"]);
      assert.deepEqual(getActiveConfigs().map((item) => item.path), ["COM1", "COM3"]);
      if (mode === "standalone") assert.equal(await readFile(snapshot, "utf8"), saved);
    } finally {
      const config_id = mode === "managed" ? row.config_id.slice(0, -1) + "0" : "COM1";
      await deconfigureGPSDevice({ path: "COM1", config_id });
    }
  });
}

for (const data of [{ path: " Simulation://old" }, { path: "/dev/ttyUSB0", simulation_mode: true }]) {
  test(`managed restore rejects ${JSON.stringify(data)} and continues with valid ports`, async (t) => {
    t.mock.method(globalThis, "fetch", async () => Response.json([{ ...row, config_data: data }, row]));
    await restoreRuntimeConfigs();
    assert.deepEqual(attempts, [row.config_data.path]);
  });
  test(`standalone restore rejects ${JSON.stringify(data)} before projecting saved fields`, async () => {
    for (const key of Object.keys(managed)) delete process.env[key];
    await writeFile(process.env.PIPHI_GPS_CONFIG_PATH!, JSON.stringify([data]));
    await restoreRuntimeConfigs();
    assert.deepEqual(attempts, []);
  });
}
