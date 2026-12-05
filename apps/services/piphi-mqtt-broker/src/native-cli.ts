import { loadNativeBrokerConfig } from "./native-config.js";
import { createNativeBrokerRuntime } from "./native-runtime.js";
import { runNativeWorker } from "./native-worker.js";
import { NativeStateRecoveryRequired } from "./native-state.js";
import { resolveNativeBundle } from "./native-bundle.js";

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
  const plan = loadNativeBrokerConfig({
    platform: process.platform as "win32" | "darwin", stateRoot: value("--state-root"), allowLanBinding: args.includes("--allow-lan"),
  }, args.includes("--port") ? { ...process.env, PORT: value("--port") } : process.env);
  if (args.includes("--bundle-root") && (args.includes("--binary") || args.includes("--sha256"))) throw new Error("Ambiguous binary selection");
  const binary = args.includes("--bundle-root")
    ? await resolveNativeBundle(value("--bundle-root"), plan.platform, process.arch)
    : { executable: value("--binary"), sha256: value("--sha256") };
  const runtime = await createNativeBrokerRuntime(plan, binary);
  const stop = new AbortController();
  const cancel = () => stop.abort();
  process.on("SIGINT", cancel);
  process.on("SIGTERM", cancel);
  try {
    await runNativeWorker(plan, runtime, {
      signal: stop.signal,
      onReady: (generation, pid) => console.log(JSON.stringify({ status: "ready", generation: generation.id, pid, port: generation.connection.port })),
    });
    console.log(JSON.stringify({ status: "stopped" }));
  } finally {
    process.removeListener("SIGINT", cancel);
    process.removeListener("SIGTERM", cancel);
  }
}

main().catch(error => {
  if (error instanceof NativeStateRecoveryRequired) {
    console.error(JSON.stringify({ status: "manual-recovery-required", brokerPid: error.brokerPid, guardianPid: error.guardianPid }));
    process.exitCode = 1;
    return;
  }
  console.error("Native development worker failed; no backend has been enabled.");
  process.exitCode = 1;
});
