import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";

test("installed bundle renders Core telemetry and refuses unauthorized commands", async () => {
  const node = () => ({
    classList: { toggle() {}, add() {} },
    setAttribute(key, value) { this[key] = value; },
    addEventListener(type, fn) { this[type] = fn; }
  });
  const buttons = Object.fromEntries(["start", "pause", "return_home", "locate", "clean_rooms"]
    .map(action => [action, { ...node(), dataset: { action } }]));
  const kitchen = { ...node(), dataset: { room: "k" } };
  const svg = { ...node(), querySelectorAll: () => [kitchen] };
  const status = node(), battery = node();
  const root = {
    querySelector: key => ({ svg, ".battery": battery, "[role=status]": status })[key],
    querySelectorAll: () => Object.values(buttons)
  };
  const binding = { deviceId: "bot", configId: "cfg", integrationId: "local", capabilityId: "vacuum_map" };
  const bindings = [binding, { ...binding, capabilityId: "battery_percent" },
    { ...binding, deviceId: "other", capabilityId: "vacuum_rooms" }]
    .map((binding, i) => ({ id: i ? binding.capabilityId : "vacuum", binding }));
  const calls = [];
  let emit, stopped, ready, canExecute = true;
  const host = {
    getContext: () => ({ binding, bindings, permissions: ["host.executeCommand"] }),
    getSettings: () => ({}),
    subscribeState(params, callback) {
      assert.deepEqual([...params.capabilityIds], ["vacuum_map", "battery_percent"]);
      emit = callback;
      return () => { stopped = true; };
    },
    getAvailableCommands({ slotId }) {
      assert.equal(slotId, "vacuum");
      return { canExecute, commands: ["start", "clean_rooms", "factory_reset"].map(id => ({ id })) };
    },
    executeCommand: request => { calls.push(JSON.parse(JSON.stringify(request))); return { ok: true }; },
    ready: options => { ready = options.height; }
  };
  const window = { ...node(), PiPhiWidgetHost: host };
  const code = readFileSync(new URL("../assets/vacuum-map.mjs", import.meta.url), "utf8");
  await vm.runInNewContext(`(async () => {${code}\n})()`, {
    window, document: { querySelector: () => root }, setTimeout: (...args) => setTimeout(...args).unref(), clearTimeout
  });
  assert.equal(ready, 520);
  await buttons.start.click();
  assert.equal(calls.length, 0);
  const map = { width: 200, height: 120, vacuum_position: { x: 14, y: 25 },
    vacuum_rooms: [{ id: "k", name: "Kitchen <north>", polygon: [{x:0,y:0},{x:50,y:0},{x:50,y:40}] }],
    cleaning_path: Array.from({ length: 8000 }, (_, x) => ({ x, y: 3 })) };
  let time = Date.now() - 5000;
  async function freshMap() {
    emit({ kind: "snapshot", data: { primaryFreshness: { tone: "ready" },
      primaryState: { capability_id: "vacuum_map", value: map, collected_at: ++time },
      states: [{ capability_id: "battery_percent", value: 72 }] } });
    await new Promise(setImmediate);
  }
  await freshMap();
  assert.equal(svg.viewBox, "0 0 200 120");
  assert.match(svg.innerHTML, /Kitchen &lt;north&gt;/);
  assert.match(svg.innerHTML, /cx="14" cy="25"/);
  assert.equal(svg.innerHTML.split(" L ").length, 5000);
  assert.equal(battery.textContent, "72%");
  emit({ kind: "point", data: { capabilityId: "battery_percent", value: 68 } });
  assert.equal(battery.textContent, "68%");
  assert.match(svg.innerHTML, /Kitchen/);
  await buttons.pause.click();
  await buttons.clean_rooms.click();
  buttons.locate.dataset.action = "factory_reset";
  await buttons.locate.click();
  canExecute = false;
  await buttons.start.click();
  assert.deepEqual(calls, []);
  assert.ok(buttons.start.disabled);
  canExecute = true;
  await freshMap();
  kitchen.keydown({ key: "Enter", preventDefault() {} });
  await buttons.clean_rooms.click();
  assert.deepEqual(calls, []);
  await buttons.clean_rooms.click();
  await buttons.start.click();
  assert.deepEqual(calls, [
    { slotId: "vacuum", commandName: "clean_rooms", args: { room_ids: ["k"] } },
    { slotId: "vacuum", commandName: "start", args: {} }
  ]);
  for (const state of ["stale", "offline", "reconnecting", "error", "denied"]) {
    emit({ kind: "status", status: state });
    await buttons.start.click();
    assert.equal(status.textContent, state);
  }
  assert.equal(calls.length, 2);
  emit({ kind: "snapshot", data: { primaryFreshness: { tone: "stale" },
    primaryState: { capability_id: "vacuum_map", value: map } } });
  await buttons.start.click();
  assert.equal(calls.length, 2);
  await freshMap();
  host.getAvailableCommands = async () => {
    emit({ kind: "status", status: "denied" });
    return { canExecute: true, commands: [{ id: "start" }] };
  };
  await buttons.start.click();
  assert.equal(calls.length, 2);
  assert.doesNotMatch(svg.innerHTML, /Kitchen/);
  window.pagehide();
  assert.ok(stopped);
});
