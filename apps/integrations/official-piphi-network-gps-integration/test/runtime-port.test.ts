import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import test from "node:test";
import { promisify } from "node:util";

const root = new URL("../../", import.meta.url);

for (const [mode, network, fallback] of [
  ["managed", "host", false],
  ["managed", "bridge", false],
  ["manual", "host", false],
  ["managed", "host", true],
] as const) {
  test(`GPS startup: ${mode}/${network}, ${fallback ? "default" : "allocated"} port`, async (t) => {
    const dir = await mkdtemp(join(tmpdir(), "gps-startup-"));
    t.after(() => rm(dir, { recursive: true, force: true }));
    let restored = false;
    const core = createServer((req, res) => {
      restored = req.url === "/api/v2/integrations/config/fetch/all/by/container/internal?container_id=gps-test";
      res.end("[]");
    }).listen(0, "127.0.0.1");
    t.after(() => { core.closeAllConnections(); core.close(); });
    await once(core, "listening");
    const address = core.address();
    assert.ok(address && typeof address !== "string");
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      PIPHI_DISABLE_MQTT: "true",
      PIPHI_GPS_CONFIG_PATH: join(dir, "empty.json"),
      PIPHI_CORE_BASE_URL: `http://127.0.0.1:${address.port}`,
      PIPHI_CONTAINER_ID: "gps-test",
      PIPHI_INTEGRATION_INTERNAL_TOKEN: "test-only",
      PIPHI_RUNTIME_MODE: mode,
      PIPHI_RUNTIME_NETWORK_MODE: network,
      NO_PROXY: "*",
    };
    delete env.PORT;
    let port = 3080;
    if (!fallback) {
      const reservation = createServer().listen(0, "127.0.0.1");
      await once(reservation, "listening");
      const reserved = reservation.address();
      assert.ok(reserved && typeof reserved !== "string");
      port = reserved.port;
      env.PORT = String(port);
      reservation.close();
      await once(reservation, "close");
    }
    const dockerfile = await readFile(new URL("dockerfile", root), "utf8");
    const probe = dockerfile.match(/CMD node -e "(.+)"/)?.[1];
    const command = dockerfile.match(/^CMD (\[.+\])$/m)?.[1];
    assert.ok(probe && command);
    const [node, ...args] = JSON.parse(command) as string[];
    assert.equal(node, "node");
    const child = spawn(process.execPath, args, { cwd: root, env, timeout: 15000 });
    t.after(() => { child.kill(); });
    let errors = "";
    child.stderr.on("data", (chunk) => { errors += chunk; });
    const lines = createInterface({ input: child.stdout });
    let bound = "";
    for await (const line of lines) {
      if (line.includes("Server started")) {
        bound = line;
        break;
      }
    }
    assert.ok(bound, errors || "GPS failed to start");
    assert.ok(restored, "Core config restoration must precede listening");
    const host = mode === "managed" && network === "host" ? "127\\.0\\.0\\.1" : "(?:0\\.0\\.0\\.0|::)";
    assert.match(bound, new RegExp(`Server started on ${host}:${port}\\b`));
    const response = await fetch(`http://127.0.0.1:${port}/health`, { signal: AbortSignal.timeout(3000) });
    assert.equal(response.status, 200);
    const body = await response.json() as { metadata: { configured_devices: number } };
    assert.equal(body.metadata.configured_devices, 0);
    await promisify(execFile)(process.execPath, ["-e", probe], { env, timeout: 5000 });
  });
}
