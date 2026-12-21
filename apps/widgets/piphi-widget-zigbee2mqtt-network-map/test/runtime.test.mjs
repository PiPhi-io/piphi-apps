import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createPiPhiWidgetClient } from "piphi-network-widget-sdk";
import manifest from "../widget.manifest.json" with { type: "json" };

const wire = { protocol: "piphi.widget.host", version: "1" };
const snapshot = (name) => ({
  primaryState: {
    capability_id: "zigbee_network_topology", found: true,
    value: JSON.stringify({ nodes: [{ id: "a", friendly_name: name }] }),
  },
});

// Exercise the actual SDK client and its response/event guards. Only the
// parent frame and the DOM surface used by the widget are simulated.
async function mount(t, entry, bindings = [
  { id: "bridge", role: "other", binding: {} },
  { id: "saved-42", role: "bridge", binding: {} },
]) {
  const listeners = new Map();
  const elements = new Map();
  function element(selector) {
    if (!elements.has(selector)) elements.set(selector, {
      querySelector: element, querySelectorAll: () => [element(".node")],
      addEventListener: (name, fn) => listeners.set(selector + name, fn),
      dataset: { nodeId: "a" }, classList: { toggle() {} },
      focus() {}, scrollIntoView() {}, setAttribute() {},
    });
    return elements.get(selector);
  }
  const requests = [];
  const results = {
    "host.getContext": { localization: { direction: "rtl" } },
    "host.getBindings": { bindings },
    "host.getSettings": { include_routes: true },
    "host.subscribeState": { subscriptionId: "bridge-1" },
    "host.getCapabilityState": snapshot("Refreshed"),
  };
  function send(data, source = window.parent) {
    listeners.get("message")({ source, data: { ...wire, ...data } });
  }
  globalThis.window = {
    setTimeout, clearTimeout,
    addEventListener: (name, fn) => listeners.set(name, fn),
    removeEventListener: (name) => listeners.delete(name),
    parent: {
      postMessage(request) {
        requests.push(request);
        const { method, params, requestId } = request;
        const result = method === "host.translate" ? manifest.translations.en[params.key] : results[method];
        const respond = (value) => send({
          type: "piphi.widget.response", requestId, success: !(value instanceof Error), result: value,
        });
        if (typeof result === "function") result(respond);
        else respond(result);
      },
    },
  };
  globalThis.document = { querySelector: element };
  window.PiPhiWidgetHost = createPiPhiWidgetClient();
  t.after(() => {
    window.PiPhiWidgetHost.destroy();
    delete globalThis.document;
    delete globalThis.window;
  });
  await import(entry);
  for (const request of requests) {
    assert.equal(request.protocol, wire.protocol);
    assert.equal(request.version, wire.version);
    assert.equal(request.type, "piphi.widget.request");
  }
  return {
    element, results,
    calls: (method) => requests.filter((r) => r.method === `host.${method}`).map((r) => r.params),
    fire: (key, event) => listeners.get(key)(event),
    emit: (payload, source) => send({
      type: "piphi.widget.event", event: "state", subscriptionId: "bridge-1", payload,
    }, source),
  };
}

for (const mode of ["source", "bundle"]) {
  const entry = mode === "source" ? "../src/widget.js" :
    `data:text/javascript;base64,${readFileSync(manifest.entry).toString("base64")}`;
  test(`${mode}: SDK host bridge, manual scan, retry, details and teardown`, async (t) => {
    const { calls, fire, emit, results, element } = await mount(t, entry);
    assert.deepEqual(calls("ready"), [{ height: 520 }]);
    assert.equal(calls("translate").length, 7);
    assert.match(element("#piphi-widget-root").innerHTML, /dir="rtl"/);
    assert.deepEqual(calls("subscribeState"), [{ slotId: "saved-42", capabilityIds: ["zigbee_network_topology"] }]);
    emit({ kind: "snapshot", status: "live", data: { nodes: [{ id: "a", friendly_name: "<Router>" }] } });
    assert.match(element(".topology").innerHTML, /&lt;Router&gt;/);
    fire(".nodekeydown", { key: "Enter", preventDefault() {} });
    assert.match(element(".inspector").innerHTML, /&lt;Router&gt;/);
    fire(".nodedblclick");
    assert.deepEqual(calls("activateInteraction"), [{ targetId: "topology-details" }]);
    assert.deepEqual(calls("executeCommand"), []);
    const scan = fire(".scan-buttonclick");
    assert.equal(element(".scan-button").disabled, true);
    await fire(".scan-buttonclick");
    await scan;
    assert.deepEqual(calls("executeCommand"), [{ slotId: "saved-42", commandName: "refresh_network_map", args: { routes: true } }]);
    assert.deepEqual(calls("getCapabilityState"), [{ slotId: "saved-42", forceRefresh: true }]);
    results["host.executeCommand"] = new Error("denied");
    await fire(".scan-buttonclick");
    assert.equal(element(".scan-button").textContent, "Try again");
    assert.equal(element(".scan-button").disabled, false);
    assert.equal(calls("getCapabilityState").length, 1);
    results["host.executeCommand"] = { topology: { nodes: [{ id: "b" }] } };
    await fire(".scan-buttonclick");
    assert.equal(calls("getCapabilityState").length, 1);
    assert.equal(element(".scan-button").textContent, "Scan network");
    await fire("pagehide");
    assert.deepEqual(calls("unsubscribeState"), [{ subscriptionId: "bridge-1" }]);
    emit({ kind: "error" });
    assert.match(element(".summary").textContent, /1 devices/);
  });

  for (const [method, status, response, message] of [
    ["executeCommand", "offline", { topology: snapshot("Old") }, /offline/],
    ["executeCommand", "denied", {}, /does not have access/],
    ["getCapabilityState", "denied", snapshot("Old"), /does not have access/],
    ["executeCommand", "live", new Error("late failure"), /1 devices/],
    ["getCapabilityState", "live", snapshot("Old"), /1 devices/],
  ]) {
    test(`${mode}: late ${method} cannot replace newer ${status} state`, async (t) => {
      const { results, fire, emit, element, calls } = await mount(t, `${entry}#${method}-${status}`);
      emit({ kind: "snapshot", data: snapshot("Cached") });
      const pending = Promise.withResolvers();
      results[`host.${method}`] = pending.resolve;
      const scan = fire(".scan-buttonclick");
      const respond = await pending.promise;
      if (status === "live") emit({ kind: "point", data: snapshot("New") });
      else emit({ kind: "status", status });
      respond(response);
      await scan;
      assert.match(element(".summary").textContent, message);
      assert.match(element(".topology").innerHTML, status === "live" ? /New/ : /Cached/);
      if (method === "executeCommand") assert.deepEqual(calls("getCapabilityState"), []);
      assert.equal(element(".scan-button").disabled, false);
    });
  }
}

test("no bridge role prevents unscoped subscription and scan", async (t) => {
  const { calls, element } = await mount(t, "../src/widget.js?missing", [{ id: "bridge", role: "other" }]);
  assert.deepEqual(calls("subscribeState"), []);
  assert.equal(element(".scan-button").disabled, true);
  assert.match(element(".summary").textContent, /does not have access/);
});

test("live delivery does not override stale primary state", async (t) => {
  const { element, emit } = await mount(t, "../src/widget.js?freshness");
  for (const freshness of [{ stale: true }, { state: "stale" }]) {
    const data = snapshot("Cached");
    data.primaryState.freshness = freshness;
    emit({ kind: "snapshot", status: "live", data });
    assert.match(element(".summary").textContent, /out of date/);
    emit({ kind: "snapshot", status: "offline", data });
    assert.match(element(".summary").textContent, /offline/);
  }
});

test("Core snapshots and points without status render live; stale and offline preserve the map", async (t) => {
  const { element, emit, fire } = await mount(t, "../src/widget.js?state");
  emit({ kind: "snapshot", data: snapshot("Coordinator") });
  assert.match(element(".summary").textContent, /1 devices/);
  assert.match(element(".topology").innerHTML, /Coordinator/);
  emit({ kind: "error" }, {});
  assert.match(element(".summary").textContent, /1 devices/);
  const data = snapshot("Router");
  data.primaryState.freshness = { state: "stale" };
  emit({ kind: "snapshot", data });
  assert.match(element(".summary").textContent, /out of date/);
  emit({ kind: "status", status: "offline" });
  assert.match(element(".summary").textContent, /offline/);
  assert.match(element(".topology").innerHTML, /Router/);
  emit({ kind: "point", data: { value: { nodes: [{ id: "sensor" }] } } });
  assert.match(element(".summary").textContent, /1 devices/);
  assert.match(element(".topology").innerHTML, /sensor/);
  await fire(".scan-buttonclick");
  assert.match(element(".topology").innerHTML, /Refreshed/);
});
