import assert from "node:assert/strict";
import test from "node:test";

test("relative storage cannot activate a controller or dispatch writes", async () => {
  process.env.PIPHI_ZWAVE_STATE_DIR = "./relative";
  process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = "synthetic-parent";
  const { applyConfig, restorePersistedConfig, setDriverSessionFactory } = await import("../src/state.js");
  const { writeOnce } = await import("../src/write-intent.js");
  setDriverSessionFactory(() => assert.fail("driver must remain dormant"));
  assert.equal(await restorePersistedConfig(), false);
  await assert.rejects(applyConfig({ id: "dir", controller_path: "/dev/serial/by-id/mock" }), /state_directory_required/);
  await assert.rejects(writeOnce("key", {}, async () => assert.fail("write dispatched")), /state_directory_required/);
});
