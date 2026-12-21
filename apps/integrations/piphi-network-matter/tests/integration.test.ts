import assert from "node:assert/strict";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, test } from "node:test";
import { MockCoreServer } from "piphi-runtime-testkit-node";

import { createApp } from "../src/app.js";
import { ConfigStore } from "../src/config-store.js";
import { CoreClient } from "../src/core-client.js";
import { Reconciler } from "../src/reconciler.js";
import { SidecarClient } from "../src/sidecar-client.js";

const cleanups: Array<() => Promise<void>> = [];
afterEach(async () => { while (cleanups.length) await cleanups.pop()?.(); });

test("projects an authenticated On/Off snapshot, persists aliases, and forwards commands", async () => {
  const sidecar = await startSidecar();
  const directory = await mkdtemp(join(tmpdir(), "piphi-matter-parent-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  const client = new SidecarClient(sidecar.url, "sidecar-secret");
  const configs = new ConfigStore(join(directory, "config.json"));
  const reconciler = new Reconciler(client, configs, new CoreClient({}), 60_000);
  const app = createApp(reconciler, client, configs, { allowUnauthenticatedForTests: true, allowMutations: true });
  cleanups.push(() => app.close());
  await app.ready();

  const entities = await app.inject({ method: "GET", url: "/entities" });
  assert.equal(entities.statusCode, 200);
  assert.deepEqual(entities.json().entities[0], {
    id: "matter:fabric-test:node-17:1",
    device_id: "matter:fabric-test:node-17",
    name: "Desk plug",
    device_class: "switch",
    capabilities: ["connected", "switch_on"],
    available_commands: [],
    state: { connected: true, switch_on: false },
    metadata: { controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1, source: "matter_sidecar" },
  });
  assert.equal(sidecar.authorizationHeaders[0], "Bearer sidecar-secret");

  const configured = await app.inject({ method: "POST", url: "/config", payload: { controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1, alias: "Coffee maker" } });
  assert.equal(configured.statusCode, 200);
  assert.equal(configured.json().device_id, "matter:fabric-test:node-17");
  assert.equal((await app.inject({ method: "GET", url: "/entities" })).json().entities[0].name, "Coffee maker");
  assert.match(await readFile(join(directory, "config.json"), "utf8"), /Coffee maker/);

  sidecar.switchOn = true;
  const command = await app.inject({ method: "POST", url: "/command", headers: { "x-piphi-idempotency-key": "parent-turn-on" }, payload: { entity_id: "matter:fabric-test:node-17:1", command: "turn_on" } });
  assert.equal(command.statusCode, 200);
  assert.deepEqual(sidecar.commands[0], { node_id: "node-17", endpoint_id: 1, command: "turn_on", args: {},
    target: { controller_identity_hash: "fabric-test" } });
  assert.equal((await app.inject({ method: "GET", url: "/state" })).json().entities[0].state.switch_on, true);

  const publicConfig = (await app.inject({ method: "GET", url: "/config" })).body;
  assert.doesNotMatch(publicConfig, /sidecar-secret/);
  assert.doesNotMatch(publicConfig, new RegExp(sidecar.url.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));

  const diagnostics = await app.inject({ method: "GET", url: "/diagnostics" });
  assert.equal(diagnostics.statusCode, 200);
  assert.equal(diagnostics.json().schema_version, "piphi.matter.parent.diagnostics.v1");
  assert.doesNotMatch(diagnostics.body, /sidecar-secret/);
  assert.doesNotMatch(diagnostics.body, new RegExp(sidecar.url.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  const repairs = await app.inject({ method: "GET", url: "/repairs" });
  assert.deepEqual(repairs.json(), { schema_version: "piphi.matter.repairs.v1", issues: [] });
  const preflight = await app.inject({ method: "GET", url: "/preflight" });
  assert.equal(preflight.json().schema_version, "piphi.matter.preflight.v1");
  assert.equal(preflight.json().ready_for_on_network, true);
  assert.doesNotMatch(preflight.body, /sidecar-secret/);
  const deniedBackup = await app.inject({ method: "POST", url: "/backup/quiesce", payload: {} });
  assert.equal(deniedBackup.statusCode, 400);
  assert.equal(sidecar.backupQuiesceCount, 0);
  const quiescedBackup = await app.inject({
    method: "POST", url: "/backup/quiesce", payload: { confirmation: "quiesce-matter-controller" },
  });
  assert.equal(quiescedBackup.statusCode, 202);
  assert.equal(sidecar.backupQuiesceCount, 1);
  const resumedBackup = await app.inject({ method: "POST", url: "/backup/resume", payload: {} });
  assert.equal(resumedBackup.statusCode, 200);
  assert.equal(sidecar.backupResumeCount, 1);

  const commissionables = await app.inject({ method: "GET", url: "/commissioning/commissionables?timeout_seconds=5" });
  assert.equal(commissionables.statusCode, 200);
  assert.equal(commissionables.json().commissionables[0].instance_name, "fixture-device");
  const unsupportedBle = await app.inject({
    method: "POST",
    url: "/commissioning/code",
    payload: { setup_payload: "MT:BLE-NOT-SUPPORTED", network_only: false },
  });
  assert.equal(unsupportedBle.statusCode, 400);
  assert.equal(sidecar.commissioningBodies.length, 0);
  const commissioned = await app.inject({
    method: "POST",
    url: "/commissioning/code",
    payload: { setup_payload: "MT:WRITE-ONLY-CANARY", network_only: true },
  });
  assert.equal(commissioned.statusCode, 201);
  assert.doesNotMatch(commissioned.body, /WRITE-ONLY-CANARY/);
  assert.deepEqual(sidecar.commissioningBodies[0], { setup_payload: "MT:WRITE-ONLY-CANARY", network_only: true });
  const wifiCommissioned = await app.inject({
    method: "POST",
    url: "/commissioning/wifi",
    payload: { setup_payload: "MT:BLE-WRITE-ONLY", ssid: "Lab WiFi", credentials: "WIFI-WRITE-ONLY" },
  });
  assert.equal(wifiCommissioned.statusCode, 201, wifiCommissioned.body);
  assert.doesNotMatch(wifiCommissioned.body, /BLE-WRITE-ONLY|WIFI-WRITE-ONLY|Lab WiFi/);
  assert.deepEqual(sidecar.wifiCommissioningBodies[0], {
    setup_payload: "MT:BLE-WRITE-ONLY", ssid: "Lab WiFi", credentials: "WIFI-WRITE-ONLY",
  });
  const threadDenied = await app.inject({
    method: "POST",
    url: "/commissioning/thread",
    payload: { setup_payload: "MT:THREAD-WRITE-ONLY", operational_dataset: "a".repeat(64) },
  });
  assert.equal(threadDenied.statusCode, 410);
  assert.equal(sidecar.threadCommissioningBodies.length, 0);
  const threadCommissioned = await app.inject({
    method: "POST",
    url: "/commissioning/thread",
    payload: {
      setup_payload: "MT:THREAD-WRITE-ONLY",
      operational_dataset: "a".repeat(64),
      experimental_acknowledgement: "thread",
    },
  });
  assert.equal(threadCommissioned.statusCode, 410, threadCommissioned.body);
  assert.doesNotMatch(threadCommissioned.body, /THREAD-WRITE-ONLY|a{32}/);
  assert.equal(sidecar.threadCommissioningBodies.length, 0);

  const unconfirmed = await app.inject({ method: "POST", url: "/nodes/node-17/decommission", payload: { confirm_node_id: "wrong" } });
  assert.equal(unconfirmed.statusCode, 400);
  assert.equal(sidecar.decommissionedNodes.length, 0);
  const unowned = await app.inject({ method: "POST", url: "/nodes/node-17/decommission", payload: {
    confirm_node_id: "node-17", controller_identity_hash: "fabric-test",
  } });
  assert.equal(unowned.statusCode, 403);
  assert.deepEqual(sidecar.decommissionedNodes, []);
});

test("recovers an expired stream cursor with a full snapshot before resuming", async () => {
  const sidecar = await startSidecar();
  const directory = await mkdtemp(join(tmpdir(), "piphi-matter-reconcile-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  const client = new SidecarClient(sidecar.url, "sidecar-secret");
  const reconciler = new Reconciler(client, new ConfigStore(join(directory, "config.json")), new CoreClient({}), 60_000);
  await reconciler.start();
  cleanups.push(async () => { reconciler.stop(); });

  await reconciler.poll();
  assert.equal(reconciler.status().cursor, 1);
  sidecar.switchOn = true;
  sidecar.expireCursor = true;
  await reconciler.poll();

  assert.equal(reconciler.status().cursor, 9);
  assert.equal(reconciler.entities()[0]?.state.switch_on, true);
  assert.equal(sidecar.snapshotRequests, 2);
});

test("rejects invalid or stale targets and scopes disabled endpoint removal to the active fabric", async () => {
  const sidecar = await startSidecar();
  const core = await new MockCoreServer().start();
  cleanups.push(() => core.stop());
  const directory = await mkdtemp(join(tmpdir(), "piphi-matter-scope-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  const configs = new ConfigStore(join(directory, "config.json"));
  const client = new SidecarClient(sidecar.url, "sidecar-secret");
  const reconciler = new Reconciler(client, configs, new CoreClient({
    containerId: "matter-parent", baseUrl: sidecar.url, eventEndpoint: `${core.baseUrl}/api/v2/events/ingest`, token: "test",
  }), 60_000);
  const app = createApp(reconciler, client, configs, { allowUnauthenticatedForTests: true });
  cleanups.push(() => app.close());
  const target = { controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1 };
  const submit = (fields: Record<string, unknown>) => app.inject({
    method: "POST", url: "/config", payload: { ...target, ...fields },
  });
  for (const fields of [
    { controller_identity_hash: undefined }, { controller_identity_hash: "other" },
    { enabled: "false" }, { enabled: null }, { alias: false }, { alias: null }, { node_id: 17 },
    ...["1", true, null, -1, 1.2, 2].map((endpoint_id) => ({ endpoint_id })),
  ]) {
    assert.ok([400, 422].includes((await submit(fields)).statusCode), JSON.stringify(fields));
  }
  sidecar.controllerHash = "other";
  assert.equal((await submit({ enabled: false })).statusCode, 422);
  assert.deepEqual(configs.list(), []);
  sidecar.controllerHash = "fabric-test";
  await configs.set({ ...target, controller_identity_hash: "other", enabled: true });
  const binding = {
    container_id: "matter-parent", integration_id: "44444444-4444-4444-8444-444444444444",
    config_id: "55555555-5555-4555-8555-555555555555",
  };
  assert.equal((await submit({ ...binding, id: binding.config_id })).statusCode, 200);
  assert.equal((await submit({ enabled: false })).statusCode, 200);
  assert.equal(core.eventRequests.length, 1);
  assert.equal(core.eventRequests[0]?.body?.integration_id, binding.integration_id);
  assert.equal(core.eventRequests[0]?.body?.config_id, binding.config_id);
  assert.equal(core.eventRequests[0]?.body?.type, "device.state_changed");
  assert.deepEqual(core.eventRequests[0]?.body?.data?.current, { connected: false, removed: true });
  await reconciler.fullSnapshot();
  assert.equal(core.eventRequests.length, 1);
  const removed = await app.inject({ method: "POST", url: "/nodes/node-17/decommission", payload: { confirm_node_id: "node-17", controller_identity_hash: "fabric-test" } });
  assert.equal(removed.statusCode, 200);
  assert.equal(removed.json().removed_config_count, 1);
  assert.deepEqual(configs.list(), [{ ...target, controller_identity_hash: "other", enabled: true }]);
});

const runtimeIdentity = {
  PIPHI_CONTAINER_ID: "11111111-1111-4111-8111-111111111111", PIPHI_INTEGRATION_ID: "22222222-2222-4222-8222-222222222222",
  PIPHI_INTEGRATION_INTERNAL_TOKEN: "core-parent-secret", PIPHI_MATTER_SIDECAR_TOKEN: "sidecar-secret",
};
const runtimeCore = () => new CoreClient({
  containerId: runtimeIdentity.PIPHI_CONTAINER_ID, token: runtimeIdentity.PIPHI_INTEGRATION_INTERNAL_TOKEN,
});

test("service identity checks both injected clients before polling", async () => {
  const original = process.env;
  cleanups.push(async () => { process.env = original; });
  const sidecar = await startSidecar();
  process.env = { ...original, NODE_ENV: "production", ...runtimeIdentity, PIPHI_MATTER_SIDECAR_URL: sidecar.url };
  const directory = await mkdtemp(join(tmpdir(), "matter-client-binding-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  for (const [client, core] of [
    [new SidecarClient(sidecar.url, "core-parent-secret"), runtimeCore()],
    [new SidecarClient(sidecar.url, "sidecar-secret"), new CoreClient({ token: "sidecar-secret", endpoint: sidecar.url })],
  ] as const) {
    const store = new ConfigStore(join(directory, "config.json"));
    const app = createApp(new Reconciler(client, store, core, 60_000), client, store);
    cleanups.push(() => app.close());
    await assert.rejects(async () => { await app.ready(); }, /client binding/);
  }
  assert.equal(sidecar.authorizationHeaders.length, 0);
});

test("service identity rejects foreign restored bindings before polling", async () => {
  const original = process.env;
  cleanups.push(async () => { process.env = original; });
  const sidecar = await startSidecar();
  process.env = { ...original, NODE_ENV: "production", ...runtimeIdentity, PIPHI_MATTER_SIDECAR_URL: sidecar.url };
  const directory = await mkdtemp(join(tmpdir(), "matter-restore-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  const store = new ConfigStore(join(directory, "config.json"));
  await store.set({ controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1, enabled: true,
    core: { ...savedBinding, container_id: runtimeIdentity.PIPHI_CONTAINER_ID } });
  const client = new SidecarClient(sidecar.url, "sidecar-secret");
  const app = createApp(new Reconciler(client, store, runtimeCore(), 60_000), client, store);
  cleanups.push(() => app.close());
  await assert.rejects(async () => { await app.ready(); }, /restored Matter Core binding/);
  assert.equal(sidecar.snapshotRequests, 0);
});

test("production Core-facing routes require the injected Runtime SDK token", async () => {
  const original = process.env;
  try {
    const sidecar = await startSidecar();
    process.env = { ...original, NODE_ENV: "production", ...runtimeIdentity, PIPHI_MATTER_SIDECAR_URL: sidecar.url };
    const directory = await mkdtemp(join(tmpdir(), "piphi-matter-auth-"));
    cleanups.push(() => rm(directory, { recursive: true, force: true }));
    const client = new SidecarClient(sidecar.url, "sidecar-secret");
    const configs = new ConfigStore(join(directory, "config.json"));
    const app = createApp(new Reconciler(client, configs, runtimeCore(), 60_000), client, configs);
    cleanups.push(() => app.close());
    await app.ready();

    assert.equal((await app.inject({ method: "GET", url: "/health" })).statusCode, 200);
    assert.equal((await app.inject({ method: "GET", url: "/entities" })).statusCode, 401);
    const headers = { "x-piphi-integration-token": "core-parent-secret", "x-container-id": runtimeIdentity.PIPHI_CONTAINER_ID };
    for (const invalid of [
      { "x-piphi-integration-token": "core-parent-secret" }, { ...headers, "x-container-id": "other" },
      { ...headers, authorization: "Bearer core-parent-secret" }, { ...headers, "x-piphi-integration-token": ["core-parent-secret", "ignored"] },
      { "x-container-id": headers["x-container-id"], authorization: "Bearer core-parent-secret trailing" },
      { "x-container-id": headers["x-container-id"], authorization: ["Bearer core-parent-secret", "Bearer ignored"] },
    ]) assert.equal((await app.inject({ method: "GET", url: "/entities", headers: invalid as Record<string, string | string[]> })).statusCode, 401);
    const { api } = JSON.parse(await readFile(new URL("../../manifest.json", import.meta.url), "utf8"));
    for (const key of ["health", "entities", "command", "config", "ui_config"]) {
      assert.ok(api.required.includes(key), `missing required route: ${key}`);
      assert.match(api.endpoints[key], /^\/[^/\\]/);
    }
    const url = api.endpoints.ui_config;
    assert.equal((await app.inject({ method: "GET", url })).statusCode, 401);
    const response = await app.inject({ method: "GET", url, headers });
    assert.equal(response.statusCode, 200);
    assert.doesNotMatch(response.body, /core-parent-secret|sidecar-secret|setup_payload|passphrase|ssid/i);
    assert.ok(!response.body.includes(sidecar.url));
    const { schema } = response.json();
    assert.equal(schema.type, "object");
    assert.deepEqual(schema.required, ["controller_identity_hash", "node_id", "endpoint_id"]);
    assert.deepEqual(Object.keys(schema.properties).sort(), ["alias", "controller_identity_hash", "enabled", "endpoint_id", "node_id"]);
    const controller = schema.properties.controller_identity_hash;
    assert.equal(controller.default, "fabric-test");
    assert.equal(controller.const, "fabric-test");
    assert.equal(controller.readOnly, true);
    assert.equal(schema.properties.node_id.type, "string");
    assert.equal(schema.properties.endpoint_id.type, "integer");
    assert.equal(schema.properties.endpoint_id.minimum, 1);
    assert.equal(schema.properties.alias.type, "string");
    assert.equal(schema.properties.enabled.type, "boolean");
    assert.equal(schema.properties.enabled.default, true);

    const binding = { integration_id: runtimeIdentity.PIPHI_INTEGRATION_ID, container_id: runtimeIdentity.PIPHI_CONTAINER_ID,
      config_id: savedBinding.config_id, id: savedBinding.config_id };
    const draft = { controller_identity_hash: controller.default, node_id: "node-17", endpoint_id: 1, alias: "Lamp" };
    assert.equal((await app.inject({ method: "POST", url: "/config", headers, payload: draft })).json().validated, true);
    assert.deepEqual(configs.list(), []);
    assert.equal((await app.inject({ method: "POST", url: "/config", headers,
      payload: { ...draft, ...binding, integration_id: savedBinding.integration_id } })).statusCode, 400);
    const configure = (node_id: string, enabled: boolean) => app.inject({
      method: "POST", url: api.endpoints.config, headers,
      payload: { ...draft, ...binding, node_id, enabled },
    });
    assert.equal((await configure("unknown", true)).statusCode, 422);
    assert.equal((await configure("node-17", false)).statusCode, 200);
    assert.deepEqual((await app.inject({ method: "GET", url: api.endpoints.entities, headers })).json().entities, []);
    assert.equal((await configure("node-17", true)).statusCode, 200);
    assert.equal((await app.inject({ method: "GET", url: api.endpoints.entities, headers })).json().entities[0].name, "Lamp");
    const deconfigure = (config: unknown, auth = headers) => app.inject({
      method: "POST", url: "/deconfigure", headers: auth, payload: { config },
    });
    const identity = { controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1 };
    assert.equal((await deconfigure(identity, { ...headers, "x-piphi-integration-token": "wrong" })).statusCode, 401);
    assert.equal((await deconfigure({ node_id: "node-17" })).statusCode, 400);
    assert.equal((await deconfigure({ ...identity, controller_identity_hash: "other" })).statusCode, 200);
    assert.equal(configs.list().length, 1);
    assert.equal((await deconfigure(identity)).statusCode, 200);
    assert.equal((await deconfigure(identity)).statusCode, 200);
    assert.deepEqual(configs.list(), []);
    assert.equal((await app.inject({ method: "GET", url: api.endpoints.entities, headers })).json().entities[0].name, "Desk plug");
    assert.deepEqual(sidecar.decommissionedNodes, []);
    assert.equal(sidecar.commissioningBodies.length, 0);
    assert.equal((await app.inject({
      method: "GET",
      url: "/entities",
      headers,
    })).statusCode, 200);
  } finally {
    process.env = original;
  }
});

test("retries an unacknowledged removal on idle polls with one event ID and stops after acknowledgement", async () => {
  const sidecar = await startSidecar();
  const directory = await mkdtemp(join(tmpdir(), "piphi-matter-retry-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  const requests: Record<string, any>[] = [];
  const server = createServer(async (request, response) => {
    requests.push(await body(request));
    json(response, requests.length === 1 ? 503 : 200, { accepted: requests.length > 1 });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  cleanups.push(async () => { server.close(); });
  const address = server.address();
  assert.ok(address && typeof address !== "string");
  const configs = new ConfigStore(join(directory, "config.json"));
  const client = new SidecarClient(sidecar.url, "sidecar-secret");
  const reconciler = new Reconciler(client, configs, new CoreClient({
    containerId: "matter-parent", eventEndpoint: `http://127.0.0.1:${address.port}/events/ingest`, token: "test",
  }), 60_000);
  const app = createApp(reconciler, client, configs, { allowUnauthenticatedForTests: true });
  cleanups.push(() => app.close());
  const payload = {
    controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1,
    container_id: "matter-parent", integration_id: "44444444-4444-4444-8444-444444444444",
    config_id: "55555555-5555-4555-8555-555555555555", id: "55555555-5555-4555-8555-555555555555",
    enabled: false,
  };
  assert.equal((await app.inject({ method: "POST", url: "/config", payload })).statusCode, 200);
  assert.equal(reconciler.status().delivery_error, "core_delivery_failed");
  await reconciler.poll();
  await reconciler.poll();
  assert.equal(requests.length, 2);
  assert.ok(requests[0]?.event_id);
  assert.equal(requests[0]?.event_id, requests[1]?.event_id);
  assert.equal(reconciler.status().delivery_error, null);
});

async function controlFixture() {
  const sidecar = await startSidecar();
  const directory = await mkdtemp(join(tmpdir(), "matter-authority-"));
  cleanups.push(() => rm(directory, { recursive: true, force: true }));
  const config = { controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1 };
  const start = async () => {
    const store = new ConfigStore(join(directory, "config.json"));
    const client = new SidecarClient(sidecar.url, "sidecar-secret");
    const reconciler = new Reconciler(client, store, new CoreClient({
      token: "test", containerId: "matter-parent", baseUrl: sidecar.url,
    }), 60_000);
    const app = createApp(reconciler, client, store, { allowMutations: true, allowUnauthenticatedForTests: true });
    await app.ready();
    return app;
  };
  let app = await start();
  cleanups.push(() => app.close());
  const post = (url: string, payload: object) => app.inject({ method: "POST", url, payload });
  const command = () => post("/command", { command: "turn_on", entity_id: "matter:fabric-test:node-17:1" });
  return {
    sidecar, command, app,
    configure: () => post("/config", { ...config, ...savedBinding, id: savedBinding.config_id }),
    forget: () => post("/deconfigure", { config }),
    leave: (extra = {}) => post("/nodes/node-17/decommission", { confirm_node_id: "node-17", controller_identity_hash: "fabric-test", ...extra }),
    restart: async () => { await app.close(); app = await start(); },
    denied: async () => {
      const requests = sidecar.authorizationHeaders.length;
      const entities = (await app.inject({ method: "GET", url: "/entities" })).json().entities;
      assert.equal(entities.length, 1);
      assert.deepEqual(entities[0].available_commands, []);
      assert.equal((await command()).statusCode, 403);
      assert.equal(sidecar.authorizationHeaders.length, requests);
    },
  };
}

test("OnOff rejects conflicting aliases and coercion before dispatch", async () => {
  const f = await controlFixture();
  assert.equal((await f.configure()).statusCode, 200);
  for (const extra of [
    { node_id: "other" }, { endpoint_id: 2 }, { endpoint_id: true }, { endpoint_id: [1] },
    { device_id: "other" }, { target: { endpoint_id: 2 } }, { target: { entity_id: "other" } },
    { nodeId: "other" }, { controller_identity_hash: "other" }, { command: ["turn_on"] }, { command: "toggle" },
  ]) {
    const response = await f.app.inject({ method: "POST", url: "/command",
      headers: { "x-piphi-idempotency-key": "conflict" },
      payload: { command: "turn_on", entity_id: "matter:fabric-test:node-17:1", ...extra } });
    assert.ok(response.statusCode >= 400, JSON.stringify(extra));
    assert.equal(f.sidecar.commands.length, 0);
  }
});

test("OnOff disconnect holds authority until handler settles and releases on error", { timeout: 5000 }, async () => {
  const f = await controlFixture();
  assert.equal((await f.configure()).statusCode, 200);
  function gate() {
    let resolve!: () => void;
    const promise = new Promise<void>(done => { resolve = done; });
    return { resolve, promise };
  }
  const entered = gate();
  const resume = gate();
  const closed = gate();
  f.sidecar.onCommand = async () => { entered.resolve(); await resume.promise; };
  f.sidecar.commandFault = "timeout";
  const base = await f.app.listen({ host: "127.0.0.1", port: 0 });
  f.app.server.once("connection", socket => socket.once("close", () => closed.resolve()));
  const controller = new AbortController();
  const pending = fetch(`${base}/command`, {
    method: "POST", headers: { "content-type": "application/json" }, signal: controller.signal,
    body: JSON.stringify({ command: "turn_on", entity_id: "matter:fabric-test:node-17:1" }),
  }).catch(() => undefined);
  try {
    await entered.promise;
    controller.abort();
    await pending;
    await closed.promise;
    assert.equal((await f.forget()).statusCode, 409);
  } finally { resume.resolve(); }
  for (let attempt = 0; attempt < 50; attempt++) {
    const response = await f.forget();
    if (response.statusCode !== 409) return assert.equal(response.statusCode, 200);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.fail("disconnected request wedged the mutation guard");
});

for (const fault of ["unchanged", "wrong_endpoint", "ack_only", "timeout", "replay"] as const) {
  test(`OnOff cannot confirm ${fault} after dispatch`, async () => {
    const f = await controlFixture();
    assert.equal((await f.configure()).statusCode, 200);
    f.sidecar.commandFault = fault;
    const response = await f.command();
    assert.equal(f.sidecar.commands.length, 1);
    assert.equal(response.statusCode, 422, response.body);
    assert.deepEqual(response.json(), { ok: false, error: "matter_write_unconfirmed", retryable: false });
  });
}

test("local forget leaves discovery visible but revokes control across restart until reconfigured", async () => {
  const f = await controlFixture();
  assert.equal((await f.configure()).statusCode, 200);
  assert.equal((await f.command()).statusCode, 200);
  assert.equal(f.sidecar.commands.length, 1);
  assert.equal((await f.forget()).statusCode, 200);
  assert.equal(f.sidecar.forgotten, true);
  await f.denied();
  await f.restart();
  await f.denied();
  assert.equal((await f.configure()).statusCode, 200);
  assert.equal(f.sidecar.forgotten, false);
  assert.equal((await f.command()).statusCode, 200);
  assert.equal(f.sidecar.commands.length, 2);
  assert.deepEqual(f.sidecar.decommissionedNodes, []);
});

test("failed leave survives restart, blocks replay and never retries an ambiguous operation", async () => {
  const f = await controlFixture();
  assert.equal((await f.configure()).statusCode, 200);
  assert.equal((await f.command()).statusCode, 200);
  f.sidecar.failLeave = true;
  assert.equal((await f.leave()).statusCode, 503);
  await f.denied();
  await f.restart();
  await f.denied();
  assert.equal((await f.configure()).statusCode, 409);
  assert.equal((await f.leave()).statusCode, 409);
  f.sidecar.failLeave = false;
  const retry = { retry: true, controller_identity_hash: "fabric-test" };
  f.sidecar.controllerHash = "other";
  assert.equal((await f.leave(retry)).statusCode, 409);
  f.sidecar.controllerHash = "fabric-test";
  assert.equal(f.sidecar.decommissionedNodes.length, 1);
  assert.equal((await f.leave(retry)).statusCode, 409);
  f.sidecar.nodePresent = false;
  const verified = await f.leave(retry);
  assert.equal(verified.statusCode, 200);
  assert.equal(verified.json().controller_absent, true);
  assert.equal(verified.json().physical_fabric_removal_confirmed, false);
  assert.equal(f.sidecar.decommissionedNodes.length, 1);
});

test("only the user-reviewed enrollment can be removed and inventory proves controller removal only", async () => {
  const f = await controlFixture();
  f.sidecar.enrollment = "new";
  assert.equal((await f.configure()).statusCode, 200);
  assert.equal((await f.leave()).statusCode, 409);
  assert.equal((await f.leave({ confirm_enrollment_id: "old" })).statusCode, 409);
  f.sidecar.secondOwner = true;
  assert.equal((await f.leave({ confirm_enrollment_id: "new" })).statusCode, 403);
  assert.deepEqual(f.sidecar.decommissionedNodes, []);
  f.sidecar.secondOwner = false;
  const result = await f.leave({ confirm_enrollment_id: "new" });
  assert.equal(result.statusCode, 200);
  assert.equal(result.json().controller_absent, true);
  assert.equal(result.json().physical_fabric_removal_confirmed, false);
  assert.equal(f.sidecar.confirmedEnrollment, "new");
});

test("lost departure response reconciles confirmed absence without resending the destructive command", async () => {
  const f = await controlFixture();
  assert.equal((await f.configure()).statusCode, 200);
  f.sidecar.failLeave = true;
  assert.equal((await f.leave()).statusCode, 503);
  f.sidecar.nodePresent = false;
  await f.restart();
  assert.equal(f.sidecar.decommissionedNodes.length, 1);
  f.sidecar.nodePresent = true;
  await f.restart();
  await f.denied();
  assert.equal((await f.configure()).statusCode, 200);
  assert.equal(f.sidecar.decommissionedNodes.length, 1);
});

const savedBinding = {
  container_id: "matter-parent", integration_id: "44444444-4444-4444-8444-444444444444",
  config_id: "55555555-5555-4555-8555-555555555555",
};

interface SidecarFixture {
  onCommand?: () => Promise<void>;
  commandFault?: "unchanged" | "wrong_endpoint" | "ack_only" | "timeout" | "replay";
  forgotten?: boolean;
  secondOwner?: boolean;
  enrollment?: string;
  confirmedEnrollment?: unknown;
  failLeave?: boolean;
  controllerHash: string;
  url: string;
  authorizationHeaders: Array<string | undefined>;
  commands: Array<Record<string, unknown>>;
  switchOn: boolean;
  expireCursor: boolean;
  snapshotRequests: number;
  commissioningBodies: Array<Record<string, unknown>>;
  wifiCommissioningBodies: Array<Record<string, unknown>>;
  threadCommissioningBodies: Array<Record<string, unknown>>;
  decommissionedNodes: string[];
  nodePresent: boolean;
  backupQuiesceCount: number;
  backupResumeCount: number;
}

async function startSidecar(): Promise<SidecarFixture> {
  const fixture: SidecarFixture = {
    url: "", controllerHash: "fabric-test", authorizationHeaders: [], commands: [], switchOn: false, expireCursor: false, snapshotRequests: 0,
    commissioningBodies: [], wifiCommissioningBodies: [], threadCommissioningBodies: [], decommissionedNodes: [], nodePresent: true,
    backupQuiesceCount: 0, backupResumeCount: 0,
  };
  const sharedSnapshot = JSON.parse(await readFile(
    new URL("../../../../services/piphi-matter-js-sidecar/contract/snapshot-v1.json", import.meta.url),
    "utf8",
  )) as Record<string, any>;
  const server = createServer(async (request, response) => {
    fixture.authorizationHeaders.push(request.headers.authorization);
    if (request.url?.startsWith("/api/v2/integrations/config/fetch/all/by/container/internal?container_id=matter-parent")
      && request.headers["x-piphi-integration-token"] === "test") {
      const row = { ...savedBinding, active: true, user_uuid: "owner", config_data: {
        controller_identity_hash: "fabric-test", node_id: "node-17", endpoint_id: 1,
      } };
      return json(response, 200, fixture.secondOwner ? [row, { ...row, user_uuid: "other" }] : [row]);
    }
    if (request.headers.authorization !== "Bearer sidecar-secret") return json(response, 401, { error: "unauthorized" });
    const url = new URL(request.url ?? "/", "http://sidecar");
    if (url.pathname === "/v1/registry") return json(response, 200, fixture.nodePresent
      ? [{ node_id: "node-17", endpoint_id: 1, enrollment_id: fixture.enrollment }] : []);
    if (request.method === "POST" && url.pathname === "/v1/configs") {
      fixture.forgotten = false;
      return json(response, 201, { ...await body(request), enabled: true });
    }
    if (request.method === "DELETE" && url.pathname === "/v1/configs/node-17/1") {
      fixture.forgotten = true;
      return json(response, 200, { node_id: "node-17", endpoint_id: 1, removed: true });
    }
    if (url.pathname === "/v1/matter/snapshot") {
      fixture.snapshotRequests += 1;
      const snapshot = structuredClone(sharedSnapshot);
      snapshot.controller.identity_hash = fixture.controllerHash;
      snapshot.generated_at = new Date().toISOString();
      snapshot.stream_id = "stream-1";
      snapshot.latest_sequence = fixture.expireCursor ? 9 : 1;
      snapshot.nodes[0].node_id = "node-17";
      snapshot.nodes[0].matter_version = "1.6";
      snapshot.nodes[0].attributes = {
        "0/40/3": "Desk plug", "1/29/0": [{ deviceType: 0x010a }], "1/29/1": [6], "1/6/0": fixture.switchOn,
      };
      if (fixture.commandFault === "wrong_endpoint") snapshot.nodes[0].attributes["2/6/0"] = true;
      if (!fixture.nodePresent) snapshot.nodes = [];
      return json(response, 200, snapshot);
    }
    if (url.pathname === "/v1/matter/events") {
      return json(response, 200, {
        schema_version: "piphi.matter.events.v1", stream_id: "stream-1",
        first_sequence: fixture.expireCursor ? 9 : 1,
        latest_sequence: fixture.expireCursor ? 9 : 1,
        next_cursor: fixture.expireCursor ? 1 : 1,
        dropped_event_count: fixture.expireCursor ? 8 : 0,
        gap: fixture.expireCursor,
        events: [],
      });
    }
    if (url.pathname === "/v1/commands/invoke") {
      fixture.commands.push(await body(request));
      await fixture.onCommand?.();
      if (fixture.commandFault === "timeout") return json(response, 504, {});
      fixture.switchOn = !["unchanged", "wrong_endpoint"].includes(fixture.commandFault ?? "");
      if (fixture.commandFault === "ack_only") return json(response, 200, { ok: true });
      return json(response, 200, {
        ok: true, replayed: fixture.commandFault === "replay", command: "turn_on", node_id: "node-17", endpoint_id: 1,
        readback: { controller_identity_hash: "fabric-test", path: "1/6/0", value: true },
      });
    }
    if (url.pathname === "/v1/discovery/commissionables") {
      return json(response, 200, [{ instance_name: "fixture-device", addresses: ["192.0.2.10"] }]);
    }
    if (url.pathname === "/v1/preflight") {
      return json(response, 200, {
        schema_version: "piphi.matter.preflight.v1",
        ready_for_on_network: true,
        ready_for_ble_wifi: true,
        checks: { backend_connected: { status: "pass" }, external_ipv6: { status: "pass" } },
        supported_scope: ["ethernet", "wifi_on_network"],
      });
    }
    if (url.pathname === "/v1/admin/backup/quiesce") {
      fixture.backupQuiesceCount += 1;
      return json(response, 202, { quiesced: true });
    }
    if (url.pathname === "/v1/admin/backup/resume") {
      fixture.backupResumeCount += 1;
      return json(response, 200, { resumed: true });
    }
    if (url.pathname === "/v1/commission/code") {
      fixture.commissioningBodies.push(await body(request));
      fixture.nodePresent = true;
      return json(response, 201, { node_id: "node-17", endpoints: [] });
    }
    if (url.pathname === "/v1/commission/wifi") {
      fixture.wifiCommissioningBodies.push(await body(request));
      fixture.nodePresent = true;
      return json(response, 201, { node_id: "node-17", endpoints: [] });
    }
    if (url.pathname === "/v1/commission/thread") {
      fixture.threadCommissioningBodies.push(await body(request));
      fixture.nodePresent = true;
      return json(response, 201, { node_id: "node-17", endpoints: [] });
    }
    if (url.pathname === "/v1/nodes/node-17/decommission") {
      const payload = await body(request);
      fixture.decommissionedNodes.push(String(payload.confirm_node_id));
      fixture.confirmedEnrollment = payload.confirm_enrollment_id;
      if (fixture.failLeave) return json(response, 503, { error: "unknown_outcome" });
      fixture.nodePresent = false;
      return json(response, 200, { controller_absent: true, physical_fabric_removal_confirmed: false, node_id: "node-17" });
    }
    return json(response, 404, { error: "not_found" });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("fixture failed to listen");
  fixture.url = `http://127.0.0.1:${address.port}`;
  cleanups.push(() => new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve())));
  return fixture;
}

function json(response: ServerResponse, status: number, value: unknown): void {
  response.writeHead(status, { "content-type": "application/json" });
  response.end(JSON.stringify(value));
}

async function body(request: IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(Buffer.from(chunk));
  return JSON.parse(Buffer.concat(chunks).toString("utf8")) as Record<string, unknown>;
}
