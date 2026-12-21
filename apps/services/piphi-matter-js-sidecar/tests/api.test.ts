import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { assertBehaviorConditionsMatchTelemetry } from "piphi-runtime-testkit-node";

import { createApp } from "../src/app.js";
import behaviors from "../src/behaviors.json" with { type: "json" };
import { MatterSidecarService } from "../src/service.js";
import type { MatterSettings } from "../src/settings.js";
import type { MatterNodeSnapshot } from "../src/types.js";
import { FakeMatterBackend, sampleNode } from "./fake-backend.js";

async function fixture(nodes?: MatterNodeSnapshot[]) {
  const storageDir = await mkdtemp(join(tmpdir(), "piphi-matter-test-"));
  const settings: MatterSettings = {
    apiHost: "127.0.0.1",
    apiPort: 8710,
    backendHost: "127.0.0.1",
    backendPort: 5580,
    backendUrl: "ws://127.0.0.1:5580/ws",
    storageDir,
    manageBackend: false,
    enableBle: false,
    dclOffline: false,
    logManagedServer: false,
    allowControl: true,
    allowCommissioning: true,
  };
  const backend = new FakeMatterBackend(nodes);
  const service = new MatterSidecarService(backend, settings);
  const app = createApp(service, { allowUnauthenticatedForTests: true });
  return { app, backend, service, storageDir };
}

test("health, discovery, configuration, telemetry, and entities share one negotiated contract", async (t) => {
  const contactNode = sampleNode("5678");
  contactNode.attributes = {
    "0/40/3": "Contact Sensor",
    "1/29/0": [{ deviceType: 0x0015, revision: 2 }],
    "1/29/1": [69],
    "1/69/0": true,
  };
  const { app } = await fixture([sampleNode(), contactNode]);
  t.after(() => app.close());
  assert.equal((await app.inject({ method: "GET", url: "/health" })).statusCode, 200);
  const discovery = await app.inject({ method: "GET", url: "/v1/devices/discover" });
  assert.equal(discovery.statusCode, 200);
  assert.deepEqual(discovery.json()[0].command_bindings, ["refresh", "turn_off", "turn_on"]);
  const configured = await app.inject({ method: "POST", url: "/v1/configs", payload: { node_id: "1234", endpoint_id: 1, alias: "Office" } });
  assert.equal(configured.statusCode, 201);
  const configuredContact = await app.inject({
    method: "POST",
    url: "/v1/configs",
    payload: { node_id: "5678", endpoint_id: 1, alias: "Door" },
  });
  assert.equal(configuredContact.statusCode, 201);
  const telemetry = await app.inject({ method: "POST", url: "/v1/telemetry/poll" });
  assert.equal(telemetry.json()[0].state.temperature_c, 22.45);
  assertBehaviorConditionsMatchTelemetry(
    behaviors,
    telemetry.json().map((sample: { state: Record<string, unknown> }) => sample.state),
  );
  const entities = await app.inject({ method: "GET", url: "/entities" });
  assert.deepEqual(entities.json(), { entities: [] });
  const configs = await app.inject({ method: "GET", url: "/v1/configs" });
  assert.equal(configs.json()[0].alias, "Office");
});

test("health reports dependency loss as degraded", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  await app.ready();
  backend.connected = false;
  const health = await app.inject({ method: "GET", url: "/health" });
  assert.equal(health.statusCode, 503);
  assert.equal(health.json().ok, false);
});

test("network preflight is redacted and scoped to supported transports", async (t) => {
  const { app } = await fixture();
  t.after(() => app.close());
  const response = await app.inject({ method: "GET", url: "/v1/preflight" });
  assert.equal(response.statusCode, 200);
  assert.equal(response.json().schema_version, "piphi.matter.preflight.v1");
  assert.deepEqual(response.json().supported_scope, ["ethernet", "wifi_on_network"]);
  assert.equal(response.json().checks.backend_connected.status, "pass");
  assert.doesNotMatch(response.body, /credentials|operational_dataset|setup_payload/i);
});

test("node confirmation authorizes decommission but only controller absence is verified", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());

  const legacy = await app.inject({ method: "DELETE", url: "/v1/registry/1234/1" });
  assert.equal(legacy.statusCode, 410);
  assert.equal(backend.nodes.length, 1);

  const unconfirmed = await app.inject({
    method: "POST",
    url: "/v1/nodes/1234/decommission",
    payload: { confirm_node_id: "different-node" },
  });
  assert.equal(unconfirmed.statusCode, 400);
  assert.equal(backend.nodes.length, 1);

  const confirmed = await app.inject({
    method: "POST",
    url: "/v1/nodes/1234/decommission",
    payload: { confirm_node_id: "1234" },
  });
  assert.equal(confirmed.statusCode, 200);
  assert.deepEqual(confirmed.json(), controllerAbsent);
  assert.equal(backend.nodes.length, 0);
});

const controllerAbsent = {
  node_id: "1234", controller_absent: true, physical_fabric_removal_confirmed: false,
};

const depart = {
  method: "POST" as const, url: "/v1/nodes/1234/decommission", payload: { confirm_node_id: "1234" },
};

test("offline local deletion and already-absent retries never claim physical fabric removal", async (t) => {
  const { app, backend } = await fixture([{ ...sampleNode(), available: false }]);
  t.after(() => app.close());
  const remove = t.mock.method(backend, "removeNode");
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await app.inject(depart);
    assert.equal(response.statusCode, 200);
    assert.deepEqual(response.json(), controllerAbsent);
  }
  assert.equal(remove.mock.callCount(), 1);
  assert.equal((await app.inject(action("offline-deleted"))).statusCode, 422);
});

function action(key: string, node_id = "1234") {
  return {
    method: "POST" as const, url: "/v1/commands/invoke",
    headers: { "x-piphi-idempotency-key": key },
    payload: { node_id, endpoint_id: 1, command: "turn_off" },
  };
}

test("a departure is durable before inventory lookup and fences only that node", async (t) => {
  const { app, backend, service } = await fixture([sampleNode(), sampleNode("12345")]);
  t.after(() => app.close());
  await app.ready();
  await service.configure("1234", 1);
  await service.configure("12345", 1);
  let durable = false;
  backend.listNodes = async () => {
    const restored = new MatterSidecarService(new FakeMatterBackend(), service.settings);
    await restored.start();
    try {
      await assert.rejects(restored.invoke("1234", 1, "turn_off", {}), /departure/);
      durable = true;
    } finally { await restored.stop(); }
    throw new Error("inventory lost");
  };
  const response = await app.inject(depart);
  assert.ok(durable);
  assert.equal(response.statusCode, 409);
  assert.equal((await app.inject(action("blocked-before-remove"))).statusCode, 422);
  assert.equal((await app.inject(action("other-node", "12345"))).statusCode, 200);
  assert.deepEqual(service.listConfigs().map(c => c.node_id), ["12345"]);
});

test("lost removal response never restores command authority or replays on restart", async (t) => {
  const { app, backend, service } = await fixture();
  await app.ready();
  await service.configure("1234", 1);
  let attempts = 0;
  backend.removeNode = async () => { attempts++; throw new Error("ambiguous"); };
  const response = await app.inject(depart);
  await app.close();
  const restarted = createApp(new MatterSidecarService(backend, service.settings), { allowUnauthenticatedForTests: true });
  t.after(() => restarted.close());
  assert.equal((await restarted.inject(action("restart-denied"))).statusCode, 422);
  assert.equal(response.statusCode, 409);
  assert.equal((await restarted.inject({ ...action("alternate"), url: "/command" })).statusCode, 422);
  assert.equal((await restarted.inject(depart)).statusCode, 409);
  assert.deepEqual((await restarted.inject("/v1/configs")).json(), []);
  assert.deepEqual(backend.invocations, []);
  backend.nodes = [];
  const reconciled = await restarted.inject(depart);
  assert.equal(reconciled.statusCode, 200);
  assert.deepEqual(reconciled.json(), controllerAbsent);
  assert.equal(attempts, 1);
});

test("a command awaiting discovery cannot cross departure or use a numeric alias", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  const started = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  backend.getNode = async () => {
    started.resolve();
    await resume.promise;
    return sampleNode();
  };
  const running = app.inject(action("waiting")).then(response => response.statusCode);
  await started.promise;
  const removed = await app.inject(depart);
  resume.resolve();
  assert.equal(removed.statusCode, 200);
  assert.equal(await running, 422);
  assert.equal((await app.inject(action("numeric-alias", "01234"))).statusCode, 422);
  assert.deepEqual(backend.invocations, []);
});

test("an earlier command receipt cannot authorize a departing node during removal", async (t) => {
  const { app, backend } = await fixture([sampleNode(), sampleNode("5678")]);
  t.after(() => app.close());
  const request = action("before-departure");
  assert.equal((await app.inject(request)).statusCode, 200);
  const started = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  let attempts = 0;
  backend.removeNode = async () => {
    attempts++;
    started.resolve();
    await resume.promise;
    throw new Error("lost reply");
  };
  const running = app.inject(depart).then(response => response.statusCode);
  await started.promise;
  try {
    assert.equal((await app.inject(request)).statusCode, 422);
    assert.equal((await app.inject(depart)).statusCode, 409);
    const configure = (node_id: string) => app.inject({ method: "POST", url: "/v1/configs", payload: { node_id, endpoint_id: 1 } });
    assert.equal((await configure("1234")).statusCode, 409);
    assert.equal((await configure("5678")).statusCode, 201);
  } finally { resume.resolve(); }
  assert.equal(await running, 409);
  assert.equal(attempts, 1);
  assert.equal(backend.invocations.length, 1);
  assert.equal((await app.inject("/v1/configs")).json()[0].node_id, "5678");
});

test("legacy configs support local endpoint forget and failed intent persistence never reaches Matter", async (t) => {
  const { app, backend, storageDir } = await fixture();
  t.after(() => app.close());
  const path = join(storageDir, "piphi-configured-endpoints.json");
  await writeFile(path, JSON.stringify([1, 2].map(endpoint_id => ({ node_id: "1234", endpoint_id, enabled: true }))));
  const inventory = t.mock.method(backend, "listNodes");
  const physical = t.mock.method(backend, "removeNode");
  assert.equal((await app.inject({ method: "DELETE", url: "/v1/configs/1234/1" })).statusCode, 200);
  await mkdir(`${path}.tmp`);
  assert.ok((await app.inject(depart)).statusCode >= 400);
  assert.equal(inventory.mock.callCount(), 0);
  assert.equal(physical.mock.callCount(), 0);
  assert.deepEqual((await app.inject("/v1/configs")).json().map((c: { endpoint_id: number }) => c.endpoint_id), [2]);
});

test("forget fences only the discarded endpoint across discovery and restart until explicitly configured", async (t) => {
  const node = sampleNode();
  node.attributes["2/29/0"] = [{ deviceType: 0x0101, revision: 3 }];
  node.attributes["2/29/1"] = [6];
  node.attributes["2/6/0"] = true;
  const { app, backend, service } = await fixture([node]);
  const physical = t.mock.method(backend, "removeNode");
  const configure = { method: "POST" as const, url: "/v1/configs", payload: { node_id: "1234", endpoint_id: 1 } };
  assert.equal((await app.inject(configure)).statusCode, 201);
  const before = action("before-forget");
  assert.equal((await app.inject(before)).statusCode, 200);
  assert.equal((await app.inject({ method: "DELETE", url: "/v1/configs/1234/1" })).statusCode, 200);
  assert.equal((await app.inject(before)).statusCode, 422);
  assert.equal((await app.inject(action("fresh-after-forget"))).statusCode, 422);
  await app.close();
  const restored = new MatterSidecarService(backend, service.settings);
  const restarted = createApp(restored, { allowUnauthenticatedForTests: true });
  t.after(() => restarted.close());
  assert.equal((await restarted.inject("/v1/devices/discover")).statusCode, 200);
  assert.equal((await restarted.inject("/v1/matter/snapshot")).statusCode, 200);
  assert.equal((await restarted.inject({ ...action("restart-forget"), url: "/command" })).statusCode, 422);
  await assert.rejects(restored.invoke("1234", 1, "refresh", {}), /forgotten/);
  const sibling = action("raw-sibling");
  sibling.payload.endpoint_id = 2;
  assert.equal((await restarted.inject(sibling)).statusCode, 200);
  assert.equal((await restarted.inject(configure)).statusCode, 201);
  assert.equal((await restarted.inject(action("reconfigured"))).statusCode, 200);
  assert.deepEqual(backend.invocations.map(call => call.endpointId), [1, 2, 1]);
  assert.equal(physical.mock.callCount(), 0);
});

for (const reconfigure of [false, true]) {
  test(`forget cancels a command awaiting discovery (reconfigure=${reconfigure})`, async (t) => {
    const { app, backend, service } = await fixture();
    t.after(() => app.close());
    await app.ready();
    await service.configure("1234", 1);
    const started = Promise.withResolvers<void>();
    const resume = Promise.withResolvers<void>();
    const getNode = backend.getNode.bind(backend);
    backend.getNode = async id => {
      backend.getNode = getNode;
      started.resolve();
      await resume.promise;
      return getNode(id);
    };
    const running = app.inject(action("pending-forget")).then(response => response.statusCode);
    await started.promise;
    try {
      assert.equal((await app.inject({ method: "DELETE", url: "/v1/configs/1234/1" })).statusCode, 200);
      if (reconfigure) await service.configure("1234", 1);
    } finally { resume.resolve(); }
    assert.equal(await running, 422);
    assert.deepEqual(backend.invocations, []);
  });
}

for (const verification of ["present", "unavailable"]) {
  test(`removal acknowledgement stays pending when inventory is ${verification}`, async (t) => {
    const { app, backend } = await fixture();
    t.after(() => app.close());
    let attempts = 0;
    backend.removeNode = async () => {
      attempts++;
      if (verification === "unavailable") backend.listNodes = async () => { throw new Error("offline"); };
    };
    const result = await app.inject(depart);
    assert.equal(result.statusCode, 409);
    assert.deepEqual(result.json(), { ok: false, error: "matter_departure_pending" });
    assert.equal((await app.inject(action("optimistic"))).statusCode, 422);
    assert.equal((await app.inject(depart)).statusCode, 409);
    backend.listNodes = async () => [];
    assert.equal((await app.inject(depart)).statusCode, 200);
    assert.equal(attempts, 1);
  });
}

test("fresh commissioning binds future removal to the new enrollment", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  assert.equal((await app.inject(depart)).statusCode, 200);
  backend.commissionWithCode = async () => {
    backend.nodes = [sampleNode()];
    return sampleNode();
  };
  const result = await app.inject({ method: "POST", url: "/v1/commission/code", payload: { setup_payload: "MT:TEST" } });
  assert.equal(result.statusCode, 201);
  assert.equal((await app.inject(depart)).statusCode, 409);
  assert.equal((await app.inject(action("new-enrollment"))).statusCode, 200);
  assert.equal(backend.nodes.length, 1);
  const enrollment = (await app.inject("/v1/registry")).json()[0].enrollment_id;
  assert.ok(enrollment);
  assert.equal((await app.inject({ ...depart, payload: { ...depart.payload, confirm_enrollment_id: enrollment } })).statusCode, 200);
  assert.equal(backend.nodes.length, 0);
});

test("backup quiescing is confirmed, idempotent, and resumable", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());

  const denied = await app.inject({ method: "POST", url: "/v1/admin/backup/quiesce", payload: {} });
  assert.equal(denied.statusCode, 400);
  assert.equal(backend.connected, true);

  const quiesced = await app.inject({
    method: "POST",
    url: "/v1/admin/backup/quiesce",
    payload: { confirmation: "quiesce-matter-controller" },
  });
  assert.equal(quiesced.statusCode, 202);
  assert.equal(backend.connected, false);
  const repeated = await app.inject({
    method: "POST",
    url: "/v1/admin/backup/quiesce",
    payload: { confirmation: "quiesce-matter-controller" },
  });
  assert.equal(repeated.json().already_quiesced, true);

  const resumed = await app.inject({ method: "POST", url: "/v1/admin/backup/resume" });
  assert.equal(resumed.statusCode, 200);
  assert.equal(backend.connected, true);
});

test("commissioning uses the controller-assigned node ID and auto-configures endpoints", async (t) => {
  const { app } = await fixture();
  t.after(() => app.close());
  const response = await app.inject({ method: "POST", url: "/v1/commission/code", payload: { setup_payload: "MT:TEST" } });
  assert.equal(response.statusCode, 201);
  assert.equal(response.json().node_id, "9001");
  const configs = await app.inject({ method: "GET", url: "/v1/configs" });
  assert.ok(configs.json().some((item: { node_id: string }) => item.node_id === "9001"));
});

test("persistent Wi-Fi credentials and arbitrary registry entries are rejected", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  const wifi = await app.inject({ method: "POST", url: "/v1/credentials/wifi", payload: { ssid: "Lab", credentials: "super-secret" } });
  assert.equal(wifi.statusCode, 410);
  assert.equal(backend.wifiCredentials, undefined);
  const diagnostics = await app.inject({ method: "GET", url: "/diagnostics" });
  assert.ok(!diagnostics.body.includes("super-secret"));
  const registry = await app.inject({ method: "POST", url: "/v1/registry", payload: { node_id: "999", endpoint_id: 1 } });
  assert.equal(registry.statusCode, 410);
});

test("transport snapshot exposes only allow-listed Matter attributes", async (t) => {
  const node = sampleNode();
  node.attributes["0/49/0"] = "network-credentials-canary";
  node.attributes["0/62/3"] = "operational-key-canary";
  node.attributes["1/63/0"] = "group-key-canary";
  node.attributes["0/40/15"] = "serial-number-canary";
  node.attributes["0/40/18"] = "unique-id-canary";
  const { app } = await fixture([node]);
  t.after(() => app.close());

  const response = await app.inject({ method: "GET", url: "/v1/matter/snapshot" });
  assert.equal(response.statusCode, 200);
  assert.equal(response.json().schema_version, "piphi.matter.snapshot.v1");
  assert.equal(response.json().nodes[0].attributes["1/6/0"], true);
  assert.equal(response.json().nodes[0].attributes["0/40/8"], "1.0");
  assert.equal(response.json().nodes[0].attributes["0/40/10"], "1.0.0");
  assert.doesNotMatch(response.body, /canary/);
});

test("serialized snapshot matches the shared parent-sidecar wire fixture", async (t) => {
  const { app } = await fixture();
  t.after(() => app.close());

  const response = await app.inject({ method: "GET", url: "/v1/matter/snapshot" });
  assert.equal(response.statusCode, 200);
  const actual = response.json();
  actual.generated_at = "<generated-at>";
  actual.stream_id = "<stream-id>";
  const expected = JSON.parse(await readFile(new URL("../contract/snapshot-v1.json", import.meta.url), "utf8"));
  assert.deepEqual(actual, expected);
});

test("OnOff rejects conflicting aliases and coercion before dispatch", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  for (const extra of [
    { device_id: "5678" }, { entity_id: "2" }, { endpoint_id: true }, { endpoint_id: [1] }, { node_id: ["1234"] },
    { nodeId: "other" }, { target: { node_id: "other" } }, { target: { endpoint_id: 2 } }, { target: [] },
    { command: ["turn_off"] }, { command: "toggle" },
  ]) {
    const request = action(JSON.stringify(extra));
    const response = await app.inject({ ...request, payload: { ...request.payload, ...extra } });
    assert.ok(response.statusCode >= 400, JSON.stringify(extra));
    assert.equal(backend.invocations.length, 0);
  }
});

for (const timeout of [false, true]) {
  test(`OnOff blocks a second write through readback (dispatch timeout=${timeout})`, async (t) => {
    const { app, backend } = await fixture();
    t.after(() => app.close());
    const entered = Promise.withResolvers<void>();
    const resume = Promise.withResolvers<void>();
    const invoke = backend.invoke.bind(backend);
    backend.invoke = async (...args) => {
      const result = await invoke(...args);
      if (timeout && backend.invocations.length === 1) throw new Error("dispatch timeout");
      return result;
    };
    backend.readOnOff = async () => {
      if (backend.invocations.length === 1) { entered.resolve(); await resume.promise; }
      return false;
    };
    const first = app.inject(action("first")).then(response => response.statusCode);
    try {
      assert.equal(await Promise.race([entered.promise, first]), undefined, "missing post-dispatch read");
      const second = await app.inject(action("second"));
      assert.equal(second.statusCode, 422);
      assert.equal(second.json().retryable, false);
      assert.equal(backend.invocations.length, 1);
    } finally { resume.resolve(); }
    assert.equal(await first, timeout ? 422 : 200);
    assert.equal((await app.inject(action("after"))).statusCode, 200);
  });
}

test("OnOff acceptance with unchanged readback is nonretryable even on replay", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  backend.nodes[0]!.attributes["2/6/0"] = false;
  backend.invoke = async (nodeId, endpointId, command, args) => {
    backend.invocations.push({ nodeId, endpointId, command, args });
    return { accepted: true };
  };
  for (let i = 0; i < 2; i++) {
    const response = await app.inject({
      method: "POST", url: "/v1/commands/invoke",
      headers: { "x-piphi-idempotency-key": "unchanged" },
      payload: { node_id: "1234", endpoint_id: 1, command: "turn_off" },
    });
    assert.equal(response.statusCode, 422, response.body);
    assert.equal(response.json().retryable, false);
    assert.equal(response.json().error, "matter_write_unconfirmed");
    assert.equal(backend.invocations.length, 1);
  }
});

test("OnOff checks controller before dispatch and fails closed on lost readback", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  const wrong = action("wrong-controller");
  const rejected = await app.inject({ ...wrong, payload: { ...wrong.payload, target: { controller_identity_hash: "other" } } });
  assert.equal(rejected.statusCode, 422);
  assert.equal(backend.invocations.length, 0);
  backend.readOnOff = async () => { throw new Error("read-canary"); };
  const lost = await app.inject(action("lost-read"));
  assert.equal(lost.statusCode, 422);
  assert.equal(lost.json().retryable, false);
  assert.doesNotMatch(lost.body, /read-canary/);
  assert.equal(backend.invocations.length, 1);
});

test("commands fail closed and successful actions are routed to Matter.js", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  const denied = await app.inject({ method: "POST", url: "/v1/commands/invoke", payload: { node_id: "1234", endpoint_id: 1, command: "unlock" } });
  assert.equal(denied.statusCode, 400);
  const allowed = await app.inject({
    method: "POST",
    url: "/v1/commands/invoke",
    headers: { "x-piphi-idempotency-key": "matter-command-1" },
    payload: { node_id: "1234", endpoint_id: 1, command: "turn_off", args: {} },
  });
  assert.equal(allowed.statusCode, 200, allowed.body);
  assert.equal(backend.invocations[0]?.command, "turn_off");
  const arbitraryArgs = await app.inject({
    method: "POST",
    url: "/v1/commands/invoke",
    headers: { "x-piphi-idempotency-key": "matter-command-2" },
    payload: { node_id: "1234", endpoint_id: 1, command: "turn_on", args: { arbitrary: true } },
  });
  assert.equal(arbitraryArgs.statusCode, 422);
});

test("event queue is bounded and supports cursors", async (t) => {
  const { app, backend } = await fixture();
  t.after(() => app.close());
  await app.ready();
  for (let index = 0; index < 1005; index += 1) backend.emit();
  const events = await app.inject({ method: "GET", url: "/v1/events" });
  assert.equal(events.json().events.length, 1000);
  assert.equal(events.json().dropped_event_count, 5);
  const cursor = events.json().events[998].id;
  const after = await app.inject({ method: "GET", url: `/v1/events?after=${cursor}` });
  assert.equal(after.json().events.length, 1);

  const expired = await app.inject({ method: "GET", url: "/v1/events?after=evicted-or-unknown" });
  assert.equal(expired.statusCode, 409);
  assert.equal(expired.json().error, "event_cursor_expired");
  assert.equal(expired.json().recovery, "fetch_full_snapshot");
});

test("command saturation applies bounded backpressure and recovers capacity", async (t) => {
  const { app, backend, service } = await fixture();
  t.after(() => app.close());
  let release!: () => void;
  const blocked = new Promise<void>((resolve) => { release = resolve; });
  backend.invoke = async () => { await blocked; return { accepted: true }; };
  await app.ready();
  const running = Array.from({ length: 16 }, () => service.invoke("1234", 1, "refresh", {}));
  await new Promise<void>((resolve) => setImmediate(resolve));
  await assert.rejects(service.invoke("1234", 1, "turn_on", {}), (error: unknown) => (
    error instanceof Error && "statusCode" in error && error.statusCode === 429
  ));
  assert.equal(service.snapshot().active_command_count, 16);
  release();
  await Promise.all(running);
  assert.equal(service.snapshot().active_command_count, 0);
});

test("configured aliases survive a service restart", async () => {
  const first = await fixture();
  await first.app.inject({ method: "POST", url: "/v1/configs", payload: { node_id: "1234", endpoint_id: 1, alias: "Persistent alias" } });
  await first.app.close();
  const backend = new FakeMatterBackend();
  const second = createApp(new MatterSidecarService(backend, { ...first.service.settings, storageDir: first.storageDir }), { allowUnauthenticatedForTests: true });
  const configs = await second.inject({ method: "GET", url: "/v1/configs" });
  assert.equal(configs.json()[0].alias, "Persistent alias");
  await second.close();
});

test("service identity must be dedicated before any backend startup", async (t) => {
  const original = process.env;
  t.after(() => { process.env = original; });
  for (const token of [undefined, "core-only", " core-only ", "bad token"]) {
    process.env = { ...original, NODE_ENV: "production", PIPHI_INTEGRATION_INTERNAL_TOKEN: "core-only" };
    if (token === undefined) delete process.env.PIPHI_MATTER_SIDECAR_TOKEN;
    else process.env.PIPHI_MATTER_SIDECAR_TOKEN = token;
    const { app, backend } = await fixture();
    const start = t.mock.method(backend, "start");
    try { await assert.rejects(app.ready(), /SIDECAR_TOKEN/); }
    finally { await app.close(); }
    assert.equal(start.mock.callCount(), 0);
  }
});

test("production APIs require the Core-injected bearer token", async (t) => {
  const previousNodeEnv = process.env.NODE_ENV;
  const previousToken = process.env.PIPHI_MATTER_SIDECAR_TOKEN;
  process.env.NODE_ENV = "production";
  process.env.PIPHI_MATTER_SIDECAR_TOKEN = "matter-sidecar-test-token";
  t.after(() => {
    if (previousNodeEnv === undefined) delete process.env.NODE_ENV;
    else process.env.NODE_ENV = previousNodeEnv;
    if (previousToken === undefined) delete process.env.PIPHI_MATTER_SIDECAR_TOKEN;
    else process.env.PIPHI_MATTER_SIDECAR_TOKEN = previousToken;
  });

  const { app } = await fixture();
  t.after(() => app.close());
  const health = await app.inject({ method: "GET", url: "/health" });
  assert.equal(health.statusCode, 200);
  const denied = await app.inject({ method: "GET", url: "/v1/events" });
  assert.equal(denied.statusCode, 401);
  const allowed = await app.inject({
    method: "GET",
    url: "/v1/events",
    headers: { authorization: "Bearer matter-sidecar-test-token" },
  });
  assert.equal(allowed.statusCode, 200);
  const bearer = "Bearer matter-sidecar-test-token";
  for (const headers of [
    { authorization: `${bearer} trailing` }, { authorization: [bearer, bearer] },
    { authorization: bearer, "x-piphi-integration-token": "dual" },
  ]) {
    assert.equal((await app.inject({ method: "GET", url: "/v1/events", headers })).statusCode, 401);
  }
});
