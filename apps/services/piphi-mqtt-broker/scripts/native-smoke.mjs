// Developer demo only: two real brokers, synthetic credentials and disposable
// loopback state. Not part of the distributed worker or an admission gate.
import assert from "node:assert/strict";
import { rm, stat } from "node:fs/promises";
import { createServer } from "node:net";
import { join } from "node:path";

import { loadNativeBrokerConfig } from "../dist/src/native-config.js";
import { createNativeBrokerRuntime } from "../dist/src/native-runtime.js";
import { runNativeWorker } from "../dist/src/native-worker.js";
import { nativeFixture } from "../dist/tests/native-state-fixture.js";

const args = process.argv.slice(2);
if (args.includes("--help")) {
  console.log("Native demo: --binary <absolute Mosquitto path> --sha256 <reviewed binary hash>");
  process.exit(0);
}
const value = flag => {
  const index = args.indexOf(flag);
  if (index < 0 || !args[index + 1] || args[index + 1].startsWith("--")) throw new Error("Missing demo option");
  return args[index + 1];
};

async function main() {
  if (!["win32", "darwin"].includes(process.platform)) throw new Error("Native Windows/macOS host required");
  const executable = value("--binary");
  const sha256 = value("--sha256");
  const fixtures = [];
  const reservations = [];
  const controllers = [new AbortController(), new AbortController()];
  const jobs = [];
  let success = false;
  let ready = 0;
  const cancel = () => controllers.forEach(controller => controller.abort());
  process.on("SIGINT", cancel);
  process.on("SIGTERM", cancel);
  // Cancels only this demo's instances; it does not kill other broker processes.
  const timeout = setTimeout(() => controllers.forEach(controller => controller.abort()), 600_000);
  try {
    for (let index = 0; index < 2; index++) {
      const server = createServer();
      reservations.push(server);
      await new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(0, "127.0.0.1", resolve);
      });
      fixtures.push(await nativeFixture());
    }
    const ports = reservations.map(server => server.address().port);
    assert.notEqual(ports[0], ports[1]);
    await Promise.all(reservations.map(server => new Promise(resolve => server.close(resolve))));
    for (let index = 0; index < 2; index++) {
      jobs.push((async () => {
        const fixture = fixtures[index];
        const plan = loadNativeBrokerConfig({ platform: process.platform, stateRoot: fixture.root }, {
          MQTT_USERNAME: "fixture", MQTT_PASSWORD_SECRET_FILE: fixture.secret,
          MQTT_ALLOW_PLAINTEXT: "true", MQTT_HOST: "127.0.0.1", MQTT_PORT: String(ports[index]),
        });
        const runtime = await createNativeBrokerRuntime(plan, { executable, sha256 });
        await runNativeWorker(plan, runtime, {
          signal: controllers[index].signal,
          onReady: (_, pid) => {
            console.log(JSON.stringify({ status: "ready", instance: index + 1, port: ports[index], pid }));
            if (++ready === 2) setTimeout(() => controllers.forEach(controller => controller.abort()), 500);
          },
        });
      })());
    }
    await Promise.all(jobs);
    assert.equal(ready, 2, "Both independent brokers must become ready");
    for (const fixture of fixtures) {
      assert.ok((await stat(join(fixture.plan.dataDir, "mosquitto.db"))).size > 0, "Persistence database missing after stop");
    }
    success = true;
    console.log(JSON.stringify({ status: "stopped", instances: 2, persisted: true }));
  } finally {
    clearTimeout(timeout);
    controllers.forEach(controller => controller.abort());
    for (const server of reservations) if (server.listening) server.close();
    await Promise.allSettled(jobs);
    process.removeListener("SIGINT", cancel);
    process.removeListener("SIGTERM", cancel);
    for (const fixture of fixtures) {
      if (success) await rm(fixture.root, { recursive: true, force: true });
      else console.error(`Disposable diagnostic state retained: ${fixture.root}`);
    }
  }
}

main().catch(() => {
  console.error("Native two-broker demo failed; no service or existing broker was modified.");
  process.exitCode = 1;
});
