import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { ConfigStore } from "../src/config-store.js";
import type { CoreClient } from "../src/core-client.js";
import { Reconciler } from "../src/reconciler.js";
import { settingsFromEnv } from "../src/settings.js";
import type { SidecarClient } from "../src/sidecar-client.js";

test("duplicate restored endpoint cannot select a Core owner or partially activate", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "matter-duplicate-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const path = join(dir, "config.json");
  const store = new ConfigStore(path);
  const runtime = settingsFromEnv({
    PIPHI_MATTER_SIDECAR_URL: "http://127.0.0.1:8710", PIPHI_MATTER_SIDECAR_TOKEN: "test-side",
    PIPHI_INTEGRATION_INTERNAL_TOKEN: "test-parent", PIPHI_CONTAINER_ID: "00000000-0000-0000-0000-000000000001",
    PIPHI_INTEGRATION_ID: "00000000-0000-0000-0000-000000000002",
  });
  const record = (id: number) => ({ controller_identity_hash: "fabric", node_id: "17", endpoint_id: 1,
    enabled: true, core: { container_id: runtime.coreContainerId, integration_id: runtime.coreIntegrationId,
      config_id: `00000000-0000-0000-0000-00000000000${id}` } });
  let calls = 0;
  const peer = { assertBinding() {}, async snapshot() { calls++; throw new Error("unexpected snapshot"); } };
  const reconciler = new Reconciler(peer as unknown as SidecarClient, store,
    { assertBinding() {} } as unknown as CoreClient, 60000);
  t.after(() => reconciler.stop());
  const pending = [{ controller_identity_hash: "other", node_id: "18" }];
  for (const data of [[record(3), record(4)], { endpoints: [record(4), record(3)], pending }]) {
    await writeFile(path, JSON.stringify(data));
    await assert.rejects(reconciler.start(runtime), /duplicate.*endpoint/i);
    assert.equal(calls, 0);
    assert.deepEqual(store.list(), []);
    assert.equal(store.pending("other", "18"), undefined);
  }
  await writeFile(path, JSON.stringify([record(3), { ...record(4), endpoint_id: 2 }]));
  await store.load(runtime);
  assert.equal(store.list().length, 2);
});
