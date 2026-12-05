import type { NativeBrokerProcess } from "./native-worker.js";
import type { NativeBrokerExit } from "./native-worker.js";
import { fork } from "node:child_process";
import { windowsPermissionEnvironment } from "./native-permissions.js";
import { NativeStateRecoveryRequired } from "./native-state.js";

export interface NativeProcessOptions {
  executable: string;
  args: string[];
  cwd: string;
  platform: "win32" | "darwin";
  shutdownTimeoutMs: number;
}

export async function startGuardedBroker(options: NativeProcessOptions): Promise<NativeBrokerProcess> {
  const source = import.meta.url.endsWith(".ts");
  const guardian = fork(new URL(`./native-guardian.${source ? "ts" : "js"}`, import.meta.url), [], {
    execArgv: source ? ["--import", import.meta.resolve("tsx")] : [],
    cwd: options.cwd,
    // In particular on Windows, the guardian must not die with its worker's
    // process/job boundary before it can request graceful broker shutdown.
    detached: true,
    env: options.platform === "win32" ? windowsPermissionEnvironment() : { PATH: "/usr/bin:/bin", LC_ALL: "C" },
    stdio: ["pipe", "ignore", "ignore", "ipc"],
  });
  guardian.stdin?.on("error", () => {});
  let launchSent = false;
  let pid: number | undefined;
  let clean = false;
  let knownExit = false;
  let unsafe: NativeStateRecoveryRequired | undefined;
  let resolveExit: (exit: NativeBrokerExit) => void;
  let rejectExit: (error: Error) => void;
  const exited = new Promise<NativeBrokerExit>((resolve, reject) => { resolveExit = resolve; rejectExit = reject; });
  exited.catch(() => {});
  let resolveStart: () => void;
  let rejectStart: (error: Error) => void;
  const started = new Promise<void>((resolve, reject) => { resolveStart = resolve; rejectStart = reject; });
  const uncertain = () => {
    if (knownExit) return;
    clearTimeout(startupTimer);
    unsafe ??= new NativeStateRecoveryRequired(pid, guardian.pid);
    rejectStart(unsafe);
    rejectExit(unsafe);
    guardian.stdin?.end();
    if (guardian.connected) guardian.disconnect();
    guardian.unref();
  };
  const startupTimer = setTimeout(() => {
    if (launchSent) uncertain();
    else { rejectStart(new Error("Native guardian could not start")); guardian.kill(); }
    guardian.stdin?.end();
  }, 10_000);
  guardian.on("message", value => {
    const message = value as { type?: string; pid?: number; exit?: NativeBrokerExit; clean?: boolean };
    if (message?.type === "online" && !launchSent) {
      launchSent = true;
      guardian.send({ type: "launch", options }, error => { if (error) uncertain(); });
    } else if (message?.type === "started" && Number.isSafeInteger(message.pid) && message.pid! > 0) {
      pid = message.pid;
      clearTimeout(startupTimer);
      resolveStart();
    } else if (message?.type === "exited" && message.exit) {
      knownExit = true;
      clean = message.clean === true;
      clearTimeout(startupTimer);
      resolveExit(message.exit);
      if (!pid) rejectStart(new Error("Native broker exited during launch"));
      guardian.stdin?.end();
    } else if (message?.type === "failed") {
      clearTimeout(startupTimer);
      knownExit = true; // Guardian reports launch failure before a child exists.
      resolveExit({ code: null, signal: null });
      rejectStart(new Error("Native broker could not start"));
      guardian.stdin?.end();
    } else if (message?.type === "uncertain") uncertain();
  });
  guardian.once("error", () => {
    clearTimeout(startupTimer);
    if (launchSent) uncertain();
    else rejectStart(new Error("Native guardian could not start"));
  });
  guardian.once("close", () => {
    clearTimeout(startupTimer);
    if (!knownExit) {
      if (launchSent) uncertain();
      else rejectStart(new Error("Native guardian closed before launch"));
    }
  });
  await started;
  let stopping: Promise<boolean> | undefined;
  return {
    pid: pid!, exited,
    stop: () => stopping ??= (async () => {
      if (unsafe) throw unsafe;
      if (!knownExit && guardian.connected) guardian.send({ type: "stop" }, () => {});
      guardian.stdin?.end();
      let timer: NodeJS.Timeout;
      try {
        await Promise.race([
          exited,
          new Promise<never>((_, reject) => {
            timer = setTimeout(() => { uncertain(); reject(unsafe!); }, options.shutdownTimeoutMs + 10_000);
          }),
        ]);
      } finally { clearTimeout(timer!); }
      return clean;
    })(),
  };
}
