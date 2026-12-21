import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createMockDriverFactory } from "./helpers/mock-driver.js";

test("write intent survives replay, contention and uncertain delivery without automatic resend", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "zwave-writes-"));
  process.env.PIPHI_ZWAVE_STATE_DIR = dir;
  t.after(() => rm(dir, { recursive: true, force: true }));
  const { createParentClient } = await import("./helpers/parent-client.js");
  const { setDriverSessionFactory } = await import("../src/state.js");
  const mock = createMockDriverFactory();
  let calls = 0;
  let failure = "";
  let release!: () => void;
  let started!: () => void;
  const dispatch = new Promise<void>((resolve) => { started = resolve; });
  const blocked = new Promise<void>((resolve) => { release = resolve; });
  setDriverSessionFactory((options) => ({ ...mock(options), async execute() {
    calls++;
    if (failure === "hang") { started(); await blocked; return {}; }
    if (failure) throw new Error(failure);
    return { node_id: 2 };
  } }));
  const client = createParentClient(t);
  const payload = { id: "write", controller_path: "/dev/serial/by-id/mock" };
  assert.equal((await client.inject({ method: "POST", url: "/config", payload })).statusCode, 200);
  for (const bad of [{ configId: true }, { config_id: "write", configId: "other" }]) {
    assert.equal((await client.inject({ method: "POST", url: "/deconfigure", payload: bad })).statusCode, 400);
  }
  for (const target of [{ configId: "other" }, { deviceId: false }, { nodeId: 3 }]) {
    const response = await client.inject({
      method: "POST", url: "/command",
      payload: { config_id: "write", command: "ping_node", params: { node_id: 2 }, target },
    });
    assert.equal(response.statusCode, 400);
  }
  const write = (key: string, value = true) => client.inject({
    method: "POST", url: "/command", headers: key ? { "X-PiPhi-Idempotency-Key": key } : {},
    payload: { config_id: "write", device_id: "zwave-js-service", command: "set_value",
      params: { node_id: 2, value_id: { command_class: 37, property: "currentValue" }, value } },
  });
  assert.equal((await write("")).statusCode, 400);
  assert.equal((await write("synthetic-parent-token")).statusCode, 400);
  assert.equal((await write("joined,keys")).statusCode, 400);
  const valueId = { command_class: 37, property: "currentValue" };
  const selectors = [
    { endpoint: 1 }, { endpoint_id: 1 }, { endpointId: 1 }, { value_id: valueId }, { valueId },
    { value: false }, { command_class: 38 }, { commandClass: 38 }, { property: "other" },
    { propertyKey: 1 }, { property_key: 1 },
  ];
  for (const extra of [
    ...selectors, ...selectors.map((target) => ({ target })),
    { capability_id: "ping_node" }, { command: "ping_node", capability_id: "set_value" },
  ]) {
    const response = await client.inject({
      method: "POST", url: "/command", headers: { "X-PiPhi-Idempotency-Key": "same" },
      payload: { config_id: "write", command: "set_value", params: { node_id: 2, value_id: valueId, value: true }, ...extra },
    });
    assert.equal(response.statusCode, 400, JSON.stringify(extra));
  }
  for (const invalid of [
    { endpoint: 1 }, { endpointId: 0 }, { property: "other" }, { extra: null },
    { value_id: { ...valueId, endpointId: 1 } }, { value_id: { ...valueId, endpoint_id: 1 } },
    { value_id: { ...valueId, node_id: 3 } }, { value_id: { ...valueId, extra: null } },
    { node_id: true }, { nodeId: 3 }, { valueId: { ...valueId, property: "other" } },
    ...[{ commandClass: 38 }, { command_class: true }, { endpoint: false }, { property: false },
      { property_key: true }, { property_key: 1, propertyKey: 2 }].map((fields) => ({ value_id: { ...valueId, ...fields } })),
  ]) {
    const bad = await client.inject({
      method: "POST", url: "/command", headers: { "X-PiPhi-Idempotency-Key": "same" },
      payload: { config_id: "write", command: "set_value", params: { node_id: 2, value_id: valueId, value: true, ...invalid } },
    });
    assert.equal(bad.statusCode, 400);
  }
  assert.equal(calls, 0);
  const responses = await Promise.all(Array.from({ length: 32 }, () => write("same")));
  assert.ok(responses.every((r) => r.statusCode === 200));
  assert.equal(responses.filter((r) => !r.json().replayed).length, 1);
  assert.ok(responses.every((r) => r.json().accepted_value === true && r.json().outcome === "confirmed"));
  assert.equal(calls, 1);
  assert.equal((await write("same", false)).statusCode, 409);
  const partial = createHash("sha256").update("interrupted").digest("hex");
  await writeFile(join(dir, "write-intents", partial), "");
  assert.equal((await write("interrupted")).json().outcome, "unknown");
  assert.equal((await client.inject({ method: "POST", url: "/config", payload })).statusCode, 200);
  assert.equal((await write("same")).json().replayed, true);
  assert.equal(calls, 1);
  for (const reason of ["set_value_result_pending", "set_value_result_unconfirmed", "timeout"]) {
    failure = reason;
    const before: number = calls;
    for (let i = 0; i < 2; i++) {
      const response = await write(reason);
      assert.equal(response.statusCode, 409);
      assert.equal(response.json().outcome, "unknown");
      assert.equal(response.json().retryable, false);
      assert.equal(response.json().ok, false);
    }
    assert.equal(calls, before + 1);
  }
  failure = "set_value_rejected_invalid_value";
  assert.equal((await write("invalid")).statusCode, 422);
  assert.equal((await write("invalid")).json().outcome, "rejected");
  failure = "hang";
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const pending = write("late");
  await dispatch;
  const count = calls;
  t.mock.timers.tick(8_000);
  const timeout = await pending;
  assert.equal(timeout.json().outcome, "unknown");
  assert.equal(timeout.json().retryable, false);
  assert.equal((await client.inject({ method: "POST", url: "/config", payload })).statusCode, 409);
  release();
  assert.equal((await write("late")).json().outcome, "unknown");
  assert.equal(calls, count);
});
