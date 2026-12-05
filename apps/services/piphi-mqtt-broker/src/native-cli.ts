import { loadNativeBrokerConfig } from "./native-config.js";
import { createNativeBrokerRuntime } from "./native-runtime.js";
import { runNativeWorker } from "./native-worker.js";
import { NativeStateRecoveryRequired } from "./native-state.js";
import { resolveNativeBundle } from "./native-bundle.js";
import { bindNativeChiefControl } from "./native-control.js";
import { chiefControlContract, type MqttWorkerEvent } from "./native-chief-contract.js";

const chiefMode = process.argv.includes("--chief-control");
type WithoutContract<T> = T extends unknown ? Omit<T, "contract"> : never;
const chiefEvent = (event: WithoutContract<MqttWorkerEvent>) => {
  console.log(JSON.stringify({ contract: chiefControlContract, ...event }));
};

async function main(): Promise<void> {
  const args = process.argv.slice(2);
  const value = (flag: string) => {
    const index = args.indexOf(flag);
    if (index < 0 || !args[index + 1] || args[index + 1].startsWith("--")) throw new Error("Missing native worker option");
    return args[index + 1];
  };
  if (args.includes("--help")) {
    console.log("Development only: --development --state-root <private existing root> (--bundle-root <portable bundle> | --binary <absolute Mosquitto path> --sha256 <reviewed binary hash>) [--port <port>] [--allow-lan]");
    return;
  }
  if (!args.includes("--development") || !["win32", "darwin"].includes(process.platform)) throw new Error("Development opt-in required");
  const stop = new AbortController();
  const cancel = () => stop.abort();
  process.on("SIGINT", cancel);
  process.on("SIGTERM", cancel);
  const control = chiefMode ? bindNativeChiefControl(process.stdin, stop) : undefined;
  try {
    if (control && !await control.started) {
      if (control.failed()) throw new Error("Chief control failed");
      chiefEvent({ status: "stopped" });
      return;
    }
    const plan = loadNativeBrokerConfig({
      platform: process.platform as "win32" | "darwin", stateRoot: value("--state-root"), allowLanBinding: args.includes("--allow-lan"),
    }, args.includes("--port") ? { ...process.env, PORT: value("--port") } : process.env);
    if (args.includes("--bundle-root") && (args.includes("--binary") || args.includes("--sha256"))) throw new Error("Ambiguous binary selection");
    const binary = args.includes("--bundle-root")
      ? await resolveNativeBundle(value("--bundle-root"), plan.platform, process.arch)
      : { executable: value("--binary"), sha256: value("--sha256") };
    const runtime = await createNativeBrokerRuntime(plan, binary);
    await runNativeWorker(plan, runtime, {
      signal: stop.signal,
      onReady: (generation, pid) => {
        const event = { status: "ready" as const, generation: generation.id, pid, port: generation.connection.port };
        if (chiefMode) chiefEvent(event);
        else console.log(JSON.stringify(event));
      },
    });
    if (control?.failed()) throw new Error("Chief control failed");
    if (chiefMode) chiefEvent({ status: "stopped" });
    else console.log(JSON.stringify({ status: "stopped" }));
  } finally {
    control?.dispose();
    process.removeListener("SIGINT", cancel);
    process.removeListener("SIGTERM", cancel);
  }
}

main().catch(error => {
  if (error instanceof NativeStateRecoveryRequired) {
    const event = { status: "manual-recovery-required" as const, brokerPid: error.brokerPid, guardianPid: error.guardianPid };
    if (chiefMode) chiefEvent(event);
    else console.error(JSON.stringify(event));
    process.exitCode = 1;
    return;
  }
  console.error("Native development worker failed; no backend has been enabled.");
  process.exitCode = 1;
});
