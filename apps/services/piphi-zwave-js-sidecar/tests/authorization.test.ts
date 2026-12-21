import assert from "node:assert/strict";
import test from "node:test";

import { createApp } from "../src/app.js";
import { runtime } from "../src/state.js";

test("test flags and caller-supplied credentials cannot provision a sidecar", async (t) => {
  const before = process.env;
  process.env = { ...before, NODE_ENV: "test", PIPHI_ALLOW_UNAUTHENTICATED_TESTS: "true" };
  delete process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
  delete process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN;
  t.after(() => { process.env = before; });
  const app = createApp();
  t.after(() => app.close());
  const headers = { authorization: "Bearer invented", "x-piphi-internal-token": "invented" };
  for (const url of ["/config", "/config/sync", "/command", "/v1/admin/inclusion/start", "/v1/admin/nvm/backups/a/restore"]) {
    const response = await app.inject({ method: "POST", url, headers, payload: {} });
    assert.equal(response.statusCode, 503, url);
    assert.equal(response.json().reason, "sidecar_authorization_not_configured");
  }
  assert.equal((await app.inject({ url: "/v1/zwave/events" })).statusCode, 503);
  const health = await app.inject({ url: "/health" });
  assert.equal(health.statusCode, 200);
  assert.equal(health.json().ready, false);
  for (const invalid of ["   ", "replace-with-a-long-random-token"]) {
    process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = invalid;
    process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN = "invented";
    assert.equal((await app.inject({ url: "/contract", headers })).statusCode, 503);
  }
});

test("Core identity cannot provision the parent or substitute for its bearer", async (t) => {
  const before = process.env;
  process.env = { ...before, PIPHI_ZWAVE_SIDECAR_TOKEN: "", PIPHI_INTEGRATION_INTERNAL_TOKEN: "parent" };
  t.after(() => { process.env = before; });
  const app = createApp();
  t.after(() => app.close());
  const url = "/v1/zwave/events?after=0&limit=500";
  for (const dedicated of ["", "parent", " padded ", "non-ascii-π", "bad\u0001token"]) {
    process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = dedicated;
    assert.equal((await app.inject({ url, headers: { authorization: "Bearer parent" } })).statusCode, 503);
  }
  process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = "dedicated";
  assert.equal((await app.inject({ url, headers: { authorization: "Bearer dedicated" } })).statusCode, 200);
  const original = [runtime.auth.containerId, runtime.auth.internalToken];
  for (const url of ["/config", "/telemetry/example"]) {
    await app.inject({ method: "POST", url, headers: {
      authorization: "Bearer dedicated", "x-container-id": "forged", "x-piphi-integration-token": "forged",
    }, payload: {} });
    assert.ok(runtime.auth.containerId === original[0] && runtime.auth.internalToken === original[1]);
  }
  for (const authorization of ["Bearer dedicated extra", "Basic dedicated", "Bearer parent", ["Bearer dedicated", "Bearer other"]]) {
    const headers: Record<string, string | string[]> = { authorization };
    assert.equal((await app.inject({ url, headers })).statusCode, 401);
  }
});

test("authorized example requests are gone and leave events unchanged", async (t) => {
  const before = process.env;
  process.env = { ...before, PIPHI_ZWAVE_SIDECAR_TOKEN: "dedicated", PIPHI_INTEGRATION_INTERNAL_TOKEN: "core" };
  t.after(() => { process.env = before; });
  const app = createApp();
  t.after(() => app.close());
  const headers = { authorization: "Bearer dedicated" };
  const events = await app.inject({ url: "/events", headers });
  assert.equal(events.statusCode, 200);
  for (const url of ["/events/example", "/events/device/controller/example",
    "/telemetry/example", "/telemetry/device/controller/example"]) {
    const response = await app.inject({ method: "POST", url, headers });
    assert.equal(response.statusCode, 410, url);
    assert.equal(response.json().ok, false);
  }
  assert.deepEqual((await app.inject({ url: "/events", headers })).json(), events.json());
});

test("only liveness is public when sidecar authorization is configured", async (t) => {
  const previousNodeEnv = process.env.NODE_ENV;
  const previousToken = process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
  process.env.NODE_ENV = "production";
  const previousInternal = process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN;
  process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN = "other";
  process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = "sidecar-secret";
  const app = createApp();
  t.after(async () => {
    await app.close();
    if (previousInternal === undefined) delete process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN;
    else process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN = previousInternal;
    if (previousNodeEnv === undefined) delete process.env.NODE_ENV;
    else process.env.NODE_ENV = previousNodeEnv;
    if (previousToken === undefined) delete process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
    else process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = previousToken;
  });

  assert.equal((await app.inject({ method: "GET", url: "/health" })).statusCode, 200);
  for (const authorization of ["Bearer other", "Bearer sidecar-secret extra"]) {
    assert.equal((await app.inject({ url: "/contract", headers: { authorization } })).statusCode, 401);
  }
  const routes = [
    ["GET", "/diagnostics"], ["POST", "/discover"], ["GET", "/ui-config"],
    ["POST", "/config"], ["POST", "/config/sync"], ["POST", "/deconfigure"],
    ["POST", "/deconfigure/controller"], ["GET", "/state"], ["GET", "/contract"],
    ["GET", "/entities"], ["GET", "/events"], ["GET", "/v1/zwave/events"],
    ["GET", "/v1/zwave/snapshot"], ["POST", "/events/example"],
    ["POST", "/events/device/controller/example"], ["POST", "/telemetry/example"],
    ["POST", "/telemetry/device/controller/example"], ["POST", "/command"],
    ["POST", "/v1/admin/inclusion/start"], ["POST", "/v1/admin/inclusion/stop"],
    ["POST", "/v1/admin/exclusion/start"], ["POST", "/v1/admin/exclusion/stop"],
    ["POST", "/v1/admin/nodes/2/remove-failed"], ["POST", "/v1/admin/nodes/2/replace-failed"],
    ["POST", "/v1/admin/nvm/backups"], ["POST", "/v1/admin/nvm/backups/a/restore"],
  ] as const;
  for (const [method, url] of routes) {
    const response = await app.inject({ method, url, payload: method === "POST" ? {} : undefined });
    assert.equal(response.statusCode, 401, `${method} ${url}`);
  }

  assert.equal((await app.inject({
    method: "GET",
    url: "/contract",
    headers: { authorization: "Bearer sidecar-secret" },
  })).statusCode, 200);
});
