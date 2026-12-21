import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { createApp } from "../src/app.js";
import { MatterSidecarService } from "../src/service.js";
import { loadSettings } from "../src/settings.js";
import { FakeMatterBackend } from "./fake-backend.js";

test("Core-assigned PORT controls the managed API listener", () => {
  assert.equal(loadSettings({ PORT: "43127", MATTER_API_PORT: "8711" }).apiPort, 43127);
  assert.throws(() => loadSettings({ PORT: "invalid" }), /PORT/);
});

test("the Matter API cannot be rebound away from loopback", () => {
  assert.throws(() => loadSettings({ MATTER_API_HOST: "0.0.0.0" }), /loopback-only/);
  assert.equal(loadSettings({ MATTER_API_HOST: "::1" }).apiHost, "::1");
});

test("backend listener and client independently reject unsafe settings", () => {
  for (const mode of ["true", "false"]) {
    for (const host of ["", "0.0.0.0", "::", "eth0", "example.invalid", "127.0.0.1,::"]) {
      assert.throws(() => loadSettings({ MATTER_MANAGE_BACKEND: mode, MATTER_BACKEND_HOST: host,
        MATTER_BACKEND_URL: "ws://127.0.0.1:5580/ws" }), /MATTER_BACKEND_HOST/);
    }
    for (const url of ["ws://remote.invalid:5580/ws", "wss://[::]:5580/ws", "http://127.0.0.1:5580/ws",
      "ws://127.0.0.1@remote.invalid/ws", "ws://secret@localhost/ws", "ws://127.1/ws",
      "ws://localhost:0/ws", "ws://localhost:65536/ws", "ws://localhost/ws?secret", "ws://localhost/ws#secret",
      "ws://localhost\\@remote.invalid/ws", "ws://localhost.evil/ws", "not a URL"]) {
      assert.throws(() => loadSettings({ MATTER_MANAGE_BACKEND: mode, MATTER_BACKEND_URL: url }),
        (error: Error) => /MATTER_BACKEND_URL/.test(error.message) && !error.message.includes("secret"));
    }
  }
});

test("effective local addresses agree with diagnostics without DNS", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "matter-settings-"));
  const settings = loadSettings({ MATTER_API_HOST: " localhost ", MATTER_BACKEND_HOST: "LOCALHOST",
    MATTER_BACKEND_URL: "ws://localhost:5580/ws", MATTER_STORAGE_DIR: dir });
  const app = createApp(new MatterSidecarService(new FakeMatterBackend(), settings),
    { allowUnauthenticatedForTests: true });
  t.after(async () => { await app.close(); await rm(dir, { recursive: true, force: true }); });
  const response = await app.inject({ method: "GET", url: "/diagnostics" });
  assert.equal(response.json().security.backend_bound_to_loopback, true);
  assert.equal(response.json().security.backend_loopback_basis, "managed_listener_configuration");
  assert.equal(settings.apiHost, "127.0.0.1");
  assert.equal(settings.backendHost, "127.0.0.1");
  assert.equal(settings.backendUrl, "ws://127.0.0.1:5580/ws");
  assert.equal(loadSettings({ MATTER_BACKEND_HOST: "::1", MATTER_BACKEND_PORT: "6590" }).backendUrl, "ws://[::1]:6590/ws");
  assert.equal(loadSettings({ MATTER_MANAGE_BACKEND: "false", MATTER_BACKEND_URL: "wss://[::1]:6580/ws" }).backendUrl,
    "wss://[::1]:6580/ws");
});
