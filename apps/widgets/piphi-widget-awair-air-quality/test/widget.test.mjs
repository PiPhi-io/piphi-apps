import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

import { formatReading, mountAwairWidget, scoreBand, statesFromEvent } from "../assets/awair-widget.mjs";

const bootstrap = {
  protocol: "piphi.widget.host",
  version: "1",
  type: "piphi.widget.bootstrap",
  instanceId: "awair-test",
  settings: {},
  binding: null,
  bindings: [
    { id: "score", label: "Score", role: "primary", binding: {} },
    { id: "co2", label: "CO2", role: "secondary", binding: {} },
    { id: "temperature", label: "Temperature", role: "secondary", binding: {} },
  ],
  layout: { defaultHeight: 180, minHeight: 120, maxHeight: 1200 },
};

function harness() {
  const dom = new JSDOM('<div id="piphi-widget-root"></div>');
  const callbacks = new Map();
  const interactions = [];
  const host = {
    subscribe(callback) { callback(bootstrap); return () => undefined; },
    async subscribeState({ slotId }, callback) { callbacks.set(slotId, callback); return async () => callbacks.delete(slotId); },
    async ready() { return { ok: true, height: 180 }; },
    async setHeight(height) { return { ok: true, height }; },
    async activateInteraction(targetId) { interactions.push(targetId); return { ok: true, action: "more-info", targetId }; },
  };
  return { dom, root: dom.window.document.getElementById("piphi-widget-root"), callbacks, interactions, host };
}

test("score and reading helpers normalize device data", () => {
  assert.deepEqual(scoreBand(93), { label: "Excellent", tone: "excellent" });
  assert.deepEqual(scoreBand(55), { label: "Needs attention", tone: "poor" });
  assert.equal(formatReading({ value: 612.25 }, "ppm"), "612.3 ppm");
  assert.deepEqual(statesFromEvent({ kind: "point", data: { value: 82 } }, "score")[0].id, "score");
});

test("widget covers loading, live, stale, error, interaction, and cleanup states", async () => {
  const { dom, root, callbacks, interactions, host } = harness();
  const cleanup = mountAwairWidget(root, host);
  assert.match(root.innerHTML, /aria-busy="true"/);
  await new Promise((resolve) => setTimeout(resolve, 0));
  callbacks.get("score")({ kind: "point", data: { value: 91, collected_at: new Date().toISOString() } });
  callbacks.get("co2")({ kind: "point", data: { value: 580, unit: "ppm", ts: Date.now() } });
  callbacks.get("temperature")({ kind: "point", data: { value: 20, ts: Date.now() } });
  assert.match(root.textContent, /Excellent/);
  assert.match(root.textContent, /580 ppm/);
  root.querySelector('[data-target="co2"]').click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(interactions, ["co2"]);
  callbacks.get("score")({ kind: "status", status: "stale" });
  assert.match(root.textContent, /updates delayed/);
  callbacks.get("score")({ kind: "error", error: { message: "Awair is offline" } });
  assert.match(root.innerHTML, /role="alert"/);
  assert.match(root.textContent, /Awair is offline/);
  await cleanup();
  assert.equal(callbacks.size, 0);
  dom.window.close();
});

async function timedWidget(t) {
  const { dom, root, callbacks, host } = harness();
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: Date.UTC(2026, 11, 18) });
  const cleanup = mountAwairWidget(root, host);
  t.after(async () => { await cleanup(); dom.window.close(); });
  await new Promise(resolve => setImmediate(resolve));
  const point = (id, data) => callbacks.get(id)({ kind: "point", data });
  const metric = id => root.querySelector(`[data-target="${id}"]`);
  return { callbacks, cleanup, root, metric, point };
}

test("fresh score and CO₂ cannot mask an old temperature or refresh its source time", async t => {
  const { callbacks, root, metric, point } = await timedWidget(t);
  const now = Date.now();
  callbacks.get("temperature")({ kind: "snapshot", data: { states: [
    { slot_id: "temperature", value: 21, unit: "°C", collected_at: new Date(now - 121000).toISOString(), ts: now, received_at: now },
  ] } });
  for (let i = 0; i < 100; i++) {
    point("score", { value: 94, ts: now });
    point("co2", { value: 500 + i, ts: now / 1000 });
  }
  assert.match(metric("temperature").textContent, /last known/i);
  assert.match(metric("temperature").getAttribute("aria-label"), /last known.*21 °C/i);
  assert.match(metric("co2").textContent, /599 ppm/);
  assert.doesNotMatch(root.textContent, /live|excellent/i);
  point("temperature", { value: 22, ts: now });
  assert.match(root.textContent, /Excellent/);
  assert.doesNotMatch(metric("temperature").textContent, /last known/i);
});

test("silent readings expire independently and teardown blocks late events", async t => {
  const { callbacks, root, metric, point, cleanup } = await timedWidget(t);
  point("temperature", { value: 0, ts: Date.now() - 119000 });
  point("score", { value: 93, ts: Date.now() });
  point("co2", { value: 415, ts: Date.now() });
  assert.match(root.textContent, /Excellent/);
  t.mock.timers.tick(1001);
  assert.match(metric("temperature").textContent, /last known/i);
  assert.doesNotMatch(metric("co2").textContent, /last known/i);
  t.mock.timers.tick(120000);
  assert.match(metric("co2").textContent, /last known/i);
  assert.doesNotMatch(root.textContent, /Excellent|live/i);
  point("temperature", { value: 23, ts: Date.now() });
  const late = callbacks.get("temperature");
  await cleanup();
  const html = root.innerHTML;
  late({ kind: "point", data: { value: 99, ts: Date.now() } });
  t.mock.timers.tick(240000);
  assert.equal(root.innerHTML, html);
});

test("untrusted samples and transport recovery never revive retained temperature", async t => {
  const { callbacks, root, metric, point } = await timedWidget(t);
  const now = Date.now();
  point("score", { value: 96, ts: now });
  for (const data of [
    { received_at: now }, { ts: "invalid" }, { ts: now + 1000 },
    { ts: now, retained: true }, { ts: now, available: false }, { ts: now, found: false },
    { ts: now, value: null },
  ]) {
    point("temperature", { value: 22, ...data });
    point("co2", { value: 456, ts: now });
    assert.match(metric("temperature").textContent, /unavailable|last known/i);
    assert.doesNotMatch(root.textContent, /live|excellent/i);
  }
  point("temperature", { value: 23, ts: now });
  for (const status of ["offline", "online"]) {
    callbacks.get("temperature")({ kind: "status", status });
    callbacks.get("score")({ kind: "status", status: "online" });
    assert.match(metric("temperature").textContent, /last known/i);
  }
  point("temperature", { value: 23, ts: now });
  assert.match(metric("temperature").textContent, /last known/i);
  t.mock.timers.tick(2000);
  point("temperature", { value: 24, ts: Date.now() });
  point("temperature", { value: 22, ts: now });
  assert.match(root.textContent, /Excellent/);
  assert.match(metric("temperature").textContent, /24 °/);
});

function coreSnapshot(value, time, freshness = {}, primary = {}) {
  const primaryState = {
    capability_id: "temperature", found: true, source: "telemetry", value, unit: "°C",
    collected_at: new Date(time).toISOString(), received_at: new Date().toISOString(),
    freshness: { state: "live", severity: "healthy", stale: false, label: "Live", age_seconds: 0, ...freshness },
  };
  return { kind: "snapshot", data: {
    configured: true, error: null, primaryCapabilityId: "temperature", primaryState,
    primaryFreshness: { label: "Just now", tone: "ready", ageMinutes: 0, ...primary },
    states: [primaryState, { capability_id: "co2", found: true, value: 505, collected_at: new Date().toISOString() }],
  } };
}

test("Core freshness flags override recent source time only on the affected metric", async t => {
  const { callbacks, root, metric, point } = await timedWidget(t);
  const snapshot = callbacks.get("temperature");
  point("score", { value: 92, ts: Date.now() });
  for (const [row, primary] of [
    [{ stale: true }], [{ severity: "critical" }], [{ severity: "warning" }], [{ state: "stale" }],
    [{}, { tone: "stale", label: "May be out of date" }],
    [{}, { tone: "error", label: "Live reading unavailable", ageMinutes: null }],
  ]) {
    t.mock.timers.tick(1000);
    snapshot(coreSnapshot(18, Date.now(), row, primary));
    assert.match(metric("temperature").textContent, /Last known.*18 °C/);
    assert.doesNotMatch(metric("co2").textContent, /Last known|Unavailable/);
    assert.doesNotMatch(root.textContent, /Excellent|Recent readings/);
    t.mock.timers.tick(1000);
    snapshot(coreSnapshot(23, Date.now()));
    assert.match(root.textContent, /Excellent/);
  }
});

test("out-of-order retained bursts cannot replace newer samples or block recovery", async t => {
  const { callbacks, root, metric, point } = await timedWidget(t);
  const snapshot = callbacks.get("temperature");
  const now = Date.now();
  point("score", { value: 95, ts: now });
  snapshot(coreSnapshot(24, now - 5000));
  for (let i = 1; i <= 500; i++) {
    const event = coreSnapshot(11, now - 5000 - i, { state: "stale", stale: true, severity: "warning" });
    event.data.states[0].retained = i % 2 === 1;
    snapshot(event);
  }
  assert.match(metric("temperature").textContent, /24 °C/);
  assert.match(root.textContent, /Excellent/);
  snapshot(coreSnapshot(20, now, { severity: "critical" }));
  snapshot(coreSnapshot(12, now - 2000, { stale: true }));
  assert.match(metric("temperature").textContent, /Last known.*20 °C/);
  // Only a confirmed sample can advance the replay watermark.
  snapshot(coreSnapshot(25, now - 1000));
  assert.match(metric("temperature").textContent, /25 °C/);
  assert.match(root.textContent, /Excellent/);
});

test("Core thresholds shorten but cannot extend silent expiry from collection time", async t => {
  const { callbacks, metric } = await timedWidget(t);
  const event = coreSnapshot(20, Date.now() - 5000, { threshold_seconds: 75 });
  event.data.states[1].freshness = { severity: "healthy", stale: false, threshold_seconds: 900 };
  callbacks.get("temperature")(event);
  t.mock.timers.tick(70000);
  assert.doesNotMatch(metric("temperature").textContent, /Last known/);
  t.mock.timers.tick(1);
  assert.match(metric("temperature").textContent, /Last known/);
  assert.doesNotMatch(metric("co2").textContent, /Last known/);
  t.mock.timers.tick(50000);
  assert.match(metric("co2").textContent, /Last known/);
});
