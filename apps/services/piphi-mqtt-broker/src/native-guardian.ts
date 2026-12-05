// Minimal process guardian: no credentials, transaction state or public logs.
// Parent IPC/pipe death requests broker shutdown even after an abrupt worker kill.
import { startDirectBroker } from "./native-process.js";
import type { NativeProcessOptions } from "./native-guard-client.js";
import type { NativeBrokerProcess } from "./native-worker.js";

let starting: Promise<NativeBrokerProcess> | undefined;
let shutdown: Promise<void> | undefined;
let finishing = false;

function send(value: unknown, done?: () => void): void {
  if (!process.connected) { done?.(); return; }
  process.send!(value as object, () => done?.());
}

function finish(value: unknown): void {
  if (finishing) return;
  finishing = true;
  send(value, () => {
    if (process.connected) process.disconnect();
    process.exit(0);
  });
}

function stop(): Promise<void> {
  return shutdown ??= (async () => {
    if (!starting) { finish({ type: "failed" }); return; }
    const broker = await starting.catch(() => null);
    if (!broker) { finish({ type: "failed" }); return; }
    try {
      const clean = await broker.stop();
      const exit = await broker.exited;
      finish({ type: "exited", exit, clean });
    } catch {
      // Keep the guardian alive until a confirmed exit; a connected parent
      // retains its state marker rather than guessing the process is dead.
      send({ type: "uncertain", brokerPid: broker.pid });
      await broker.exited;
      finish({ type: "exited", exit: await broker.exited, clean: false });
    }
  })();
}

process.on("disconnect", () => { void stop(); });
process.stdin.resume();
process.stdin.on("end", () => { void stop(); });
process.on("SIGTERM", () => { void stop(); });
process.on("SIGINT", () => { void stop(); });
process.on("message", value => {
  const message = value as { type?: string; options?: NativeProcessOptions };
  if (message?.type === "stop") { void stop(); return; }
  if (message?.type !== "launch" || starting || shutdown || !message.options) return;
  const options = message.options;
  if (typeof options.executable !== "string" || typeof options.cwd !== "string"
    || !Array.isArray(options.args) || options.args.some(argument => typeof argument !== "string")
    || options.platform !== process.platform || !Number.isSafeInteger(options.shutdownTimeoutMs)
    || options.shutdownTimeoutMs < 100 || options.shutdownTimeoutMs > 60_000) {
    finish({ type: "failed" });
    return;
  }
  starting = startDirectBroker(options);
  void starting.then(broker => {
    if (!process.connected || shutdown) { void stop(); return; }
    send({ type: "started", pid: broker.pid });
    void broker.exited.then(exit => {
      if (!shutdown) finish({ type: "exited", exit, clean: exit.code === 0 });
    });
  }, () => finish({ type: "failed" }));
});
send({ type: "online" });
