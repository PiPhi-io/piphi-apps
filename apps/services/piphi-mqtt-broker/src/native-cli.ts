import { loadNativeBrokerConfig } from "./native-config.js";
import { createNativeBrokerRuntime } from "./native-runtime.js";
import { runNativeWorker } from "./native-worker.js";
import { NativeStateRecoveryRequired } from "./native-state.js";
import { resolveNativeBundle } from "./native-bundle.js";
import { bindNativeChiefControl } from "./native-control.js";
import { chiefControlContract, type MqttWorkerEvent } from "./native-chief-contract.js";
import { nativeLaunchMode } from "./native-mode.js";
import { loadManagedInputs } from "./native-managed.js";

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
    console.log("Managed: --managed --chief-control --bundle-root <admitted bundle> --state-root <Chief-owned private root>. Manual: --development --state-root <private existing root> (--bundle-root <portable bundle> | --binary <absolute Mosquitto path> --sha256 <reviewed binary hash>) [--port <port>] [--allow-lan]");
    return;
  }
  const mode = nativeLaunchMode(args, process.platform);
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
    const managed = mode === "managed"
      ? await loadManagedInputs(value("--state-root"), value("--managed-inputs"), process.platform as "win32" | "darwin") : undefined;
    const environment = managed?.environment ?? process.env;
    const basePlan = loadNativeBrokerConfig({
      platform: process.platform as "win32" | "darwin", stateRoot: value("--state-root"), allowLanBinding: args.includes("--allow-lan"),
    }, args.includes("--port") ? { ...environment, PORT: value("--port") } : environment);
    const plan = Object.freeze({ ...basePlan, ownershipToken: managed?.ownershipToken });
    if (args.includes("--bundle-root") && (args.includes("--binary") || args.includes("--sha256"))) throw new Error("Ambiguous binary selection");
    const binary = args.includes("--bundle-root")
      ? await resolveNativeBundle(value("--bundle-root"), plan.platform, process.arch)
      : { executable: value("--binary"), sha256: value("--sha256") };
    const runtime = await createNativeBrokerRuntime(plan, binary);
    await runNativeWorker(plan, runtime, {
      signal: stop.signal,
      healthIntervalMs: mode === "managed" ? 15_000 : undefined,
      onHealthy: generation => chiefEvent({ status: "healthy", generation: generation.id }),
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
  console.error("Native MQTT worker failed.");
  process.exitCode = 1;
});
