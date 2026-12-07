import assert from "node:assert/strict";
import { fork } from "node:child_process";
import { once } from "node:events";
import { fileURLToPath } from "node:url";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";

import { startGuardedBroker } from "../src/native-guard-client.js";

const supported = process.platform === "win32" || process.platform === "darwin";
const source = import.meta.url.endsWith(".ts");
const brokerScript = fileURLToPath(new URL(`./native-guardian.broker.fixture.${source ? "ts" : "js"}`, import.meta.url));
const brokerArgs = [...(source ? ["--import", import.meta.resolve("tsx")] : []), brokerScript];
const alive = (pid: number) => {
  try { process.kill(pid, 0); return true; } catch { return false; }
};

test("guardian stops its child on an ordinary stop request", { skip: !supported, timeout: 15_000 }, async () => {
  const child = await startGuardedBroker({
    executable: process.execPath, args: brokerArgs, cwd: process.cwd(),
    platform: process.platform as "win32" | "darwin", shutdownTimeoutMs: 300,
  });
  try {
    await child.stop();
    await child.exited;
    assert.equal(alive(child.pid), false);
  } finally { if (alive(child.pid)) process.kill(child.pid, "SIGKILL"); }
});

test("guardian cleans up the broker when its owning worker is killed", { skip: !supported, timeout: 20_000 }, async () => {
  const owner = fork(new URL(`./native-guardian.owner.fixture.${source ? "ts" : "js"}`, import.meta.url), [], {
    execArgv: source ? ["--import", import.meta.resolve("tsx")] : [],
    stdio: ["ignore", "ignore", "ignore", "ipc"],
  });
  let pid: number | undefined;
  try {
    const message = await Promise.race([
      once(owner, "message").then(([value]) => value as { brokerPid: number }),
      once(owner, "exit").then(() => { throw new Error("Fixture owner exited before launch"); }),
    ]);
    pid = message.brokerPid;
    assert.ok(Number.isSafeInteger(pid) && pid > 0);
    const exited = once(owner, "exit");
    owner.kill("SIGKILL");
    await exited;
    const deadline = Date.now() + 12_000;
    while (alive(pid) && Date.now() < deadline) await pause(50);
    assert.equal(alive(pid), false, "A worker crash must not leave its broker running");
  } finally {
    if (owner.exitCode === null && owner.signalCode === null) owner.kill("SIGKILL");
    if (pid && alive(pid)) process.kill(pid, "SIGKILL");
  }
});
