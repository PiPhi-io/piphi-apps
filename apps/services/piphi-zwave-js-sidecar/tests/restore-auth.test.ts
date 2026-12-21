import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { createMockDriverFactory } from "./helpers/mock-driver.js";

test("persisted controller is inert until provisioned, then restores once without pairing", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "zwave-restore-"));
  const before = process.env;
  process.env = { ...before, PIPHI_ZWAVE_STATE_DIR: dir, NODE_ENV: "test", PIPHI_ALLOW_UNAUTHENTICATED_TESTS: "true" };
  delete process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN;
  delete process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
  t.after(async () => {
    process.env = before;
    await rm(dir, { recursive: true, force: true });
  });
  const path = join(dir, "controller-config.json");
  const config = JSON.stringify({ id: "saved", controller_path: "/dev/serial/by-id/mock" });
  await writeFile(path, config);
  const { createApp } = await import("../src/app.js");
  const { setDriverSessionFactory, registry, restorePersistedConfig } = await import("../src/state.js");
  const mock = createMockDriverFactory();
  const effects: string[] = [];
  setDriverSessionFactory((options) => {
    effects.push("construct");
    const session = mock(options);
    return {
      ...session,
      async start() { effects.push("start"); await session.start(); },
      async beginInclusion() { effects.push("include"); return true; },
      async beginExclusion() { effects.push("exclude"); return true; },
    };
  });
  process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN = "core-only";
  for (const token of ["", "core-only"]) {
    process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = token;
    const locked = createApp();
    await locked.ready();
    await locked.close();
    assert.deepEqual(effects, []);
    assert.deepEqual(registry.ids(), []);
    assert.equal(await readFile(path, "utf8"), config);
  }

  process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = "paired";
  const paired = createApp();
  try {
    await paired.ready();
    assert.deepEqual(effects, ["construct", "start"]);
    const response = await paired.inject({ url: "/v1/zwave/snapshot", headers: { authorization: "Bearer paired" } });
    assert.equal(response.json().config_id, "saved");
  } finally {
    await paired.close();
  }
  setDriverSessionFactory(() => { throw Object.assign(new Error("serial_missing"), { code: "ENOENT" }); });
  await assert.rejects(restorePersistedConfig(), /serial_missing/);
});
