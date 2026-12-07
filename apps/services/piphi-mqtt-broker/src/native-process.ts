import { execFile, spawn } from "node:child_process";
import { join } from "node:path";
import { promisify } from "node:util";

import type { NativeProcessOptions } from "./native-guard-client.js";
import { windowsPermissionEnvironment } from "./native-permissions.js";
import { NativeStateRecoveryRequired } from "./native-state.js";
import type { NativeBrokerExit, NativeBrokerProcess } from "./native-worker.js";

const execute = promisify(execFile);

async function within<T>(promise: Promise<T>, milliseconds: number): Promise<T | undefined> {
  let timer: NodeJS.Timeout;
  try {
    return await Promise.race([promise, new Promise<undefined>(resolve => { timer = setTimeout(() => resolve(undefined), milliseconds); })]);
  } finally { clearTimeout(timer!); }
}

async function requestWindowsShutdown(pid: number): Promise<void> {
  // Mosquitto 2.0.22's own event; Windows SIGTERM is not graceful shutdown.
  const environment = windowsPermissionEnvironment();
  const script = `
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$event = [System.Threading.EventWaitHandle]::OpenExisting('mosq' + $env:PIPHI_BROKER_PID + '_shutdown')
try { $null = $event.Set() } finally { $event.Dispose() }
[Console]::Out.WriteLine('ok')
`;
  const task = execute(join(environment.SystemRoot!, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), [
    "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64"),
  ], { shell: false, windowsHide: true, timeout: 3000, maxBuffer: 4096, env: { ...environment, PIPHI_BROKER_PID: String(pid) } });
  task.child.stdin?.end();
  if ((await task).stdout.trim() !== "ok") throw new Error("Native broker shutdown request failed");
}

/** Used inside the guardian, not as an alternate launcher/admission path. */
export async function startDirectBroker(options: NativeProcessOptions): Promise<NativeBrokerProcess> {
  if (process.platform !== options.platform || !["win32", "darwin"].includes(options.platform)) throw new Error("Unsupported native host");
  const env: NodeJS.ProcessEnv = options.platform === "win32" ? windowsPermissionEnvironment() : { PATH: "/usr/bin:/bin", LC_ALL: "C" };
  const previousMask = options.platform === "darwin" ? process.umask(0o077) : undefined;
  let child: ReturnType<typeof spawn>;
  try {
    child = spawn(options.executable, options.args, {
      cwd: options.cwd, env, shell: false, windowsHide: true,
      detached: options.platform === "darwin", stdio: "ignore",
    });
  } finally { if (previousMask !== undefined) process.umask(previousMask); }
  let result: NativeBrokerExit | undefined;
  const exited = new Promise<NativeBrokerExit>(resolve => {
    child.once("exit", (code, signal) => { result = { code, signal }; resolve(result); });
    child.once("error", () => { result = { code: null, signal: null }; resolve(result); });
  });
  await new Promise<void>((resolve, reject) => {
    child.once("spawn", resolve);
    child.once("error", () => reject(new Error("Native broker launch failed")));
  });
  const pid = child.pid!;
  let stopping: Promise<boolean> | undefined;
  return {
    pid, exited,
    stop: () => stopping ??= (async () => {
      if (result) return result.code === 0;
      let graceful = true;
      try {
        if (options.platform === "win32") await requestWindowsShutdown(pid);
        else process.kill(-pid, "SIGTERM");
      } catch { graceful = false; }
      const normal = await within(exited, options.shutdownTimeoutMs);
      if (normal) return graceful && normal.code === 0;
      try {
        if (options.platform === "win32") {
          const environment = windowsPermissionEnvironment();
          await execute(join(environment.SystemRoot!, "System32", "taskkill.exe"), ["/PID", String(pid), "/T", "/F"], {
            shell: false, windowsHide: true, timeout: 3000, maxBuffer: 4096, env: environment,
          });
        } else process.kill(-pid, "SIGKILL");
      } catch { /* Never report an unobserved process exit. */ }
      if (!await within(exited, 3000)) throw new NativeStateRecoveryRequired(pid, process.pid);
      return false;
    })(),
  };
}
