import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import test from "node:test";
import { ZWaveJsDriverSession } from "../src/driver-session.js";

test("driver startup requires both start resolution and ready; stale ready cannot revive a timeout", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const peers: EventEmitter[] = [];
  let destroyed = 0;
  class SyntheticSession extends ZWaveJsDriverSession {
    protected createDriver() {
      const peer = new EventEmitter();
      peers.push(peer);
      return Object.assign(peer, {
        controller: Object.assign(new EventEmitter(), {
          homeId: 42, ownNodeId: 1, nodes: new Map(),
          async beginInclusion() { return true; }, async stopInclusion() { return true; },
          async beginExclusion() { return true; }, async stopExclusion() { return true; },
          async removeFailedNode() {}, async replaceFailedNode() { return true; },
          async backupNVMRaw() { return Uint8Array.of(1); },
        }),
        async start() {}, async destroy() { destroyed++; },
      });
    }
  }
  const session = new SyntheticSession({ id: "ready", controller_path: "/dev/serial/by-id/synthetic" }, () => {});
  let resolved = false;
  const start = session.start().then(() => { resolved = true; });
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.equal(resolved, false);
  peers[0].emit("driver ready");
  await start;
  assert.equal(session.snapshot().lifecycle, "ready");
  const controller = (peers[0] as EventEmitter & { controller: EventEmitter }).controller;
  let endings = 0;
  const unsubscribe = session.watchAdministration("inclusion", () => { endings++; });
  peers[0].emit("inclusion stopped");
  controller.emit("exclusion stopped");
  assert.equal(endings, 0);
  controller.emit("inclusion stopped");
  assert.equal(endings, 1);
  unsubscribe();
  assert.equal(controller.listenerCount("inclusion stopped"), 0);
  await session.stop();
  const failed = assert.rejects(session.start(), /driver_ready_timeout/);
  t.mock.timers.tick(60_000);
  await failed;
  peers[1].emit("driver ready");
  assert.equal(session.snapshot().driverReady, false);
  assert.equal(destroyed, 2);
});
