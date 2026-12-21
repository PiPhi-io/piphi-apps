import assert from "node:assert/strict";
import test from "node:test";
import { applyConfig, beginExclusion, cancelCommissioning, cancelExclusion, controllerDiagnostics, createNVMBackup, executeDriverCommand,
  reconcileFailedNode, removeConfig, setDriverSessionFactory } from "../src/state.js";
import { createMockDriverFactory } from "./helpers/mock-driver.js";

const config = { id: "fenced", controller_path: "/dev/serial/by-id/mock" };

test("a hung deadline stop fences late acceptance and reports manual recovery", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const mock = createMockDriverFactory();
  let accept!: (result: boolean) => void;
  let end!: () => void;
  let generation = 0, stops = 0;
  setDriverSessionFactory((options) => {
    const session = mock(options);
    return { ...session, snapshot: () => ({ ...session.snapshot(), reconnectCount: generation }),
      watchAdministration(_kind, callback) { end = callback; return () => {}; },
      beginExclusion() { return new Promise<boolean>((resolve) => { accept = resolve; }); },
      stopExclusion() { stops++; return new Promise<boolean>(() => {}); },
    };
  });
  await applyConfig(config);
  t.after(async () => { generation++; await removeConfig(config.id); });
  const pending = assert.rejects(beginExclusion(15), /outcome_unknown/);
  t.mock.timers.tick(15_000);
  await pending;
  t.mock.timers.tick(5_000);
  accept(true);
  await new Promise<void>((resolve) => setImmediate(resolve));
  t.mock.timers.tick(300_000);
  assert.deepEqual(controllerDiagnostics().administration, {
    mode: "exclusion", phase: "uncertain", expired: true, stop_pending: true,
    start_pending: false, recovery: "manual_controller_verification_required",
  });
  await assert.rejects(cancelExclusion(), /busy/);
  end();
  await assert.rejects(beginExclusion(15), /busy/);
  assert.equal(stops, 1);
});

for (const ordering of ["stop-first", "start-first", "retired", "reconnected", "retired-while-queued"] as const) {
  test(`late successful start cleans up only its own operation: ${ordering}`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const mock = createMockDriverFactory();
    const endings: Array<() => void> = [];
    let generation = 0, stops = 0, starts = 0;
    let finishStart!: (result: boolean) => void;
    let finishStop!: (result: boolean) => void;
    const start = new Promise<boolean>((resolve) => { finishStart = resolve; });
    const stop = new Promise<boolean>((resolve) => { finishStop = resolve; });
    setDriverSessionFactory((options) => {
      const session = mock(options);
      return {
        ...session, snapshot: () => ({ ...session.snapshot(), reconnectCount: generation }),
        watchAdministration(_kind, ended) { endings.push(ended); return () => {}; },
        async beginExclusion() { return ++starts === 1 ? start : true; },
        async stopExclusion() { return ++stops === 1 ? stop : true; },
      };
    });
    await applyConfig(config);
    t.after(async () => { endings.at(-1)?.(); await removeConfig(config.id); });
    const timedOut = assert.rejects(beginExclusion(15), /outcome_unknown/);
    t.mock.timers.tick(15_000);
    await timedOut;
    const settle = () => new Promise<void>((resolve) => setImmediate(resolve));
    assert.equal(stops, 1);
    const lateWhileStopping = ordering === "start-first" || ordering === "retired-while-queued";
    if (lateWhileStopping) {
      finishStart(true);
      await settle();
      assert.equal(stops, 1);
    }
    if (ordering !== "retired-while-queued") {
      finishStop(false);
      await settle();
    }
    const replaced = ordering === "retired" || ordering === "reconnected" || ordering === "retired-while-queued";
    if (replaced) {
      if (ordering === "reconnected") generation++;
      else endings[0]();
      if (ordering === "retired-while-queued") {
        await assert.rejects(beginExclusion(15), /busy/);
        finishStop(false);
        await settle();
      }
      await beginExclusion(15);
    }
    if (!lateWhileStopping) finishStart(true);
    await settle();
    assert.equal(stops, replaced ? 1 : 2);
    if (replaced) await assert.rejects(beginExclusion(15), /busy/);
    else assert.equal(controllerDiagnostics().administration, null);
  });
}

test("uncertain starts stay fenced until trusted completion; reconnect retires only the old owner", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let generation = 0, starts = 0, stops = 0;
  const endings: Array<() => void> = [];
  const mock = createMockDriverFactory();
  setDriverSessionFactory((options) => {
    const session = mock(options);
    return { ...session, snapshot: () => ({ ...session.snapshot(), reconnectCount: generation }),
      watchAdministration(_kind: string, ended: () => void) { endings.push(ended); return () => {}; },
      async beginExclusion() {
        starts++;
        assert.ok(controllerDiagnostics().administration);
        if (starts === 1) throw new Error("transport_failed");
        if (starts === 2) return new Promise<boolean>(() => {});
        return true;
      },
      async stopExclusion() { stops++; return true; },
    };
  });
  await applyConfig(config);
  t.after(() => removeConfig(config.id).then(() => {}));
  await assert.rejects(beginExclusion(15), /outcome_unknown/);
  await assert.rejects(beginExclusion(15), /busy/);
  assert.equal(starts, 1);
  endings[0]();
  const hung = assert.rejects(beginExclusion(15), /outcome_unknown/);
  t.mock.timers.tick(15_000);
  await hung;
  await new Promise<void>((resolve) => setImmediate(resolve));
  await assert.rejects(beginExclusion(15), /busy/);
  generation++;
  assert.equal(controllerDiagnostics().administration, null);
  await beginExclusion(15);
  endings[1]();
  await assert.rejects(beginExclusion(15), /busy/);
  endings[2]();
  const before = stops;
  t.mock.timers.tick(15_000);
  assert.equal(stops, before);
  assert.equal(starts, 3);
});

test("backup holds exclusive access across awaits and cannot certify a changed session", async (t) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const mock = createMockDriverFactory();
  let generation = 0;
  setDriverSessionFactory((options) => {
    const session = mock(options);
    return { ...session, snapshot: () => ({ ...session.snapshot(), reconnectCount: generation }),
      async backupNVM() { await gate; return Uint8Array.of(1); } };
  });
  await applyConfig(config);
  t.after(() => removeConfig(config.id).then(() => {}));
  const backup = createNVMBackup();
  try {
    await assert.rejects(executeDriverCommand(config.id, "reconnect_driver", {}), /busy/);
    await assert.rejects(applyConfig(config), /busy/);
    await assert.rejects(removeConfig(config.id), /busy/);
    await assert.rejects(createNVMBackup(), /busy/);
    generation++;
  } finally { release(); }
  await assert.rejects(backup, /backup_unconfirmed/);
});

test("a controller stop event can precede the cancellation response", async (t) => {
  const mock = createMockDriverFactory();
  let end!: () => void;
  setDriverSessionFactory((options) => ({
    ...mock(options),
    watchAdministration(_kind, callback) { end = callback; return () => {}; },
    async stopExclusion() { end(); return true; },
  }));
  await applyConfig(config);
  t.after(() => removeConfig(config.id).then(() => {}));
  await beginExclusion(15);
  assert.deepEqual(await cancelExclusion(), { stopped: true });
  assert.equal(controllerDiagnostics().administration, null);
});

test("queued work excludes replacement, removal and administration; reconnect fences stale commands", async (t) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const mock = createMockDriverFactory();
  let generation = 0;
  let calls = 0;
  setDriverSessionFactory((options) => {
    const session = mock(options);
    return { ...session, snapshot: () => ({ ...session.snapshot(), reconnectCount: generation }),
      async execute() { calls++; await gate; return {}; } };
  });
  await applyConfig(config);
  t.after(() => removeConfig(config.id).then(() => {}));
  const first = executeDriverCommand(config.id, "ping_node", { node_id: 2 });
  const queued = executeDriverCommand(config.id, "ping_node", { node_id: 3 });
  const results = Promise.allSettled([first, queued]);
  try {
    await assert.rejects(applyConfig(config), /busy/);
    await assert.rejects(removeConfig(config.id), /busy/);
    await assert.rejects(createNVMBackup(), /busy/);
    generation++;
  } finally { release(); }
  assert.deepEqual((await results).map((r) => r.status), ["rejected", "rejected"]);
  assert.equal(calls, 1);
});

test("replacement owns its deadline; false stop cannot silently unlock the controller", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const mock = createMockDriverFactory();
  let stops = 0;
  setDriverSessionFactory((options) => ({ ...mock(options), async stopInclusion() { return ++stops > 1; } }));
  await applyConfig(config);
  t.after(() => removeConfig(config.id).then(() => {}));
  const result = await reconcileFailedNode("replace", 2, { dsk: "synthetic", security_classes: ["s2_authenticated"], timeout_seconds: 15 });
  assert.equal(result.stop_attempt_after_seconds, 15);
  await assert.rejects(cancelExclusion(), /busy/);
  await assert.rejects(cancelCommissioning(), /unconfirmed/);
  await assert.rejects(executeDriverCommand(config.id, "reconnect_driver", {}), /busy/);
  await assert.rejects(applyConfig(config), /busy/);
  t.mock.timers.tick(15_000);
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.equal(stops, 2);
  await executeDriverCommand(config.id, "ping_node", { node_id: 2 });
});
