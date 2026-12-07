import { startGuardedBroker } from "../src/native-guard-client.js";
import { fileURLToPath } from "node:url";

const source = import.meta.url.endsWith(".ts");
const target = new URL(`./native-guardian.broker.fixture.${source ? "ts" : "js"}`, import.meta.url);
const broker = await startGuardedBroker({
  executable: process.execPath,
  args: [...(source ? ["--import", import.meta.resolve("tsx")] : []), fileURLToPath(target)],
  cwd: process.cwd(), platform: process.platform as "win32" | "darwin", shutdownTimeoutMs: 300,
});
process.send?.({ brokerPid: broker.pid });
await broker.exited;
process.disconnect?.();
