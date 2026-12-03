// Disposable-fixture child only. Never a broker, launcher or stale-lock repairer.
import { loadNativeBrokerConfig } from "../src/native-config.js";
import { withNativeState } from "../src/native-state.js";

const root = process.argv[2];
const plan = loadNativeBrokerConfig({ platform: process.platform as "win32" | "darwin", stateRoot: root }, {
  MQTT_USERNAME: "fixture", MQTT_PASSWORD_SECRET_FILE: `${root}/secrets/password`, MQTT_ALLOW_PLAINTEXT: "true",
});
try {
  await withNativeState(plan, async () => {
    process.send?.("owned");
    await new Promise<void>(resolve => process.once("message", () => resolve()));
  });
  process.send?.("released");
} catch {
  process.send?.("blocked");
} finally {
  process.disconnect?.();
}
