import assert from "node:assert/strict";
import { fork, type ChildProcess } from "node:child_process";
import test from "node:test";

import type { NativeGeneration, NativeIdentityTransaction } from "../src/native-generation.js";
import { superviseNativeBroker, type NativeBrokerExit, type NativeBrokerRuntime } from "../src/native-worker.js";
import { NativeStateRecoveryRequired } from "../src/native-state.js";

const generation: NativeGeneration = {
  id: "11111111-1111-4111-8111-111111111111",
  brokerConfigPath: "/synthetic/config", files: {},
  connection: { host: "127.0.0.1", port: 1883, tls: false, mtls: false },
};
const credentials = { username: "fixture", password: Buffer.from("synthetic"), topic: "piphi/_health/round-trip" };

function transaction(events: string[]): NativeIdentityTransaction {
  return {
    prepare: async () => { events.push("prepare"); return generation; },
    activate: async () => { events.push("activate"); return generation; },
    commit: async () => { events.push("commit"); },
    rollback: async () => { events.push("rollback"); },
    resolveCommitted: async () => null,
  };
}

function runtime(events: string[], mode: "ready" | "reject" | "crash") {
  let child: ChildProcess | undefined;
  let exited: Promise<NativeBrokerExit>;
  let ready: Promise<void>;
  const adapter: NativeBrokerRuntime = {
    start: async () => {
      events.push("start");
      const source = import.meta.url.endsWith(".ts");
      child = fork(new URL(`./native-worker.fixture.${source ? "ts" : "js"}`, import.meta.url), [], {
        execArgv: source ? ["--import", "tsx"] : [],
        stdio: ["ignore", "ignore", "ignore", "ipc"],
      });
      exited = new Promise(resolve => child!.once("exit", (code, signal) => resolve({ code, signal })));
      ready = new Promise((resolve, reject) => {
        child!.once("message", () => resolve());
        child!.once("error", reject);
        child!.once("exit", () => reject(new Error("Fixture exited")));
      });
      ready.catch(() => {});
      return {
        pid: child.pid!, exited,
        stop: async () => {
          events.push("stop");
          if (child!.connected) child!.send("stop");
          return (await exited).code === 0;
        },
      };
    },
    probe: async () => {
      events.push("probe");
      await ready;
      if (mode === "reject") throw new Error("Synthetic authentication rejection");
      if (mode === "crash") {
        child!.send("crash");
        await exited;
      }
    },
  };
  return {
    adapter,
    cleanup: async () => {
      if (child && child.exitCode === null && child.signalCode === null) {
        child.kill("SIGKILL");
        await exited;
      }
    },
  };
}

test("native worker commits only after readiness, then stops its child on cancellation", { timeout: 10_000 }, async () => {
  const events: string[] = [];
  const host = runtime(events, "ready");
  const stop = new AbortController();
  try {
    await superviseNativeBroker(transaction(events), host.adapter, credentials, {
      signal: stop.signal, startupTimeoutMs: 3000,
      onReady: () => { events.push("ready"); stop.abort(); },
    });
    assert.deepEqual(events, ["prepare", "activate", "start", "probe", "commit", "ready", "stop"]);
  } finally { await host.cleanup(); }
});

test("failed native readiness stops the real child before rolling back", { timeout: 10_000 }, async () => {
  const events: string[] = [];
  const host = runtime(events, "reject");
  try {
    await assert.rejects(superviseNativeBroker(transaction(events), host.adapter, credentials, {
      signal: new AbortController().signal, startupTimeoutMs: 3000,
    }), /Native worker/);
    assert.deepEqual(events, ["prepare", "activate", "start", "probe", "stop", "rollback"]);
  } finally { await host.cleanup(); }
});

test("a child that exits during startup cannot commit the candidate", { timeout: 10_000 }, async () => {
  const events: string[] = [];
  const host = runtime(events, "crash");
  try {
    await assert.rejects(superviseNativeBroker(transaction(events), host.adapter, credentials, {
      signal: new AbortController().signal, startupTimeoutMs: 3000,
    }), /Native worker/);
    assert.ok(!events.includes("commit"));
    assert.equal(events.at(-1), "rollback");
  } finally { await host.cleanup(); }
});

test("uncertain process ownership does not roll back beneath a possibly live broker", async () => {
  const events: string[] = [];
  const adapter: NativeBrokerRuntime = {
    start: async () => { events.push("start"); throw new NativeStateRecoveryRequired(123, 456); },
    probe: async () => { throw new Error("Must not probe"); },
  };
  await assert.rejects(superviseNativeBroker(transaction(events), adapter, credentials, {
    signal: new AbortController().signal,
  }), error => error instanceof NativeStateRecoveryRequired);
  assert.deepEqual(events, ["prepare", "activate", "start"]);
});

test("managed health repeats authenticated probes and stops after a failed fresh probe", async () => {
  const events: string[] = [];
  const host = runtime(events, "ready");
  let probes = 0;
  const original = host.adapter.probe;
  host.adapter.probe = async (...args) => {
    await original(...args);
    if (++probes === 3) throw new Error("Broker stopped answering");
  };
  try {
    await assert.rejects(superviseNativeBroker(transaction(events), host.adapter, credentials, {
      signal: new AbortController().signal, startupTimeoutMs: 3000,
      healthIntervalMs: 100, onHealthy: () => events.push("healthy"),
    }), /Native worker/);
    assert.equal(probes, 3);
    assert.equal(events.filter(event => event === "healthy").length, 1);
    assert.equal(events.at(-1), "stop");
  } finally { await host.cleanup(); }
});
