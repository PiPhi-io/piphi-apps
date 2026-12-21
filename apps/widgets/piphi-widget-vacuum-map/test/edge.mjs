import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const { chromium } = createRequire(import.meta.url)("playwright-core");
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : { channel: "msedge" })
});
try {
  const page = await browser.newPage({ offline: true });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.clock.install();
  await page.setContent('<div id="piphi-widget-root"></div>');
  await page.evaluate(() => {
    const binding = { deviceId: "bot", configId: "cfg", integrationId: "local", capabilityId: "vacuum_map" };
    window.calls = [];
    window.PiPhiWidgetHost = {
      getSettings: async () => ({}),
      getContext: async () => ({ binding, bindings: [{ id: "vacuum", binding }], permissions: ["host.executeCommand"] }),
      subscribeState: async (_, send) => { window.send = send; return () => {}; },
      ready: () => { window.ready = true; },
      getAvailableCommands: async () => {
        if (window.hold) await new Promise(resolve => { window.release = resolve; });
        return { canExecute: !window.refuse, commands: [{ id: "start" }] };
      },
      executeCommand: async request => {
        calls.push(request);
        if (window.rejectCommand) throw new Error("Permission denied");
        return { ok: true };
      }
    };
  });
  await page.addScriptTag({ type: "module", path: fileURLToPath(new URL("../assets/vacuum-map.mjs", import.meta.url)) });
  await page.waitForFunction(() => window.ready, null, { timeout: 5000 });
  const failures = await page.evaluate(async () => {
    const failures = [];
    const start = document.querySelector('[data-action="start"]');
    const check = (condition, label) => { if (!condition) failures.push(label); };
    const settle = () => new Promise(resolve => setTimeout(resolve, 5));
    const map = { width: 120, height: 80, vacuum_position: { x: 21, y: 13 } };
    const points = Array.from({ length: 6000 }, (_, i) => ({ x: i % 120, y: i % 80 }));
    const heavy = { ...map, cleaning_path: points, vacuum_rooms: Array.from({ length: 110 },
      (_, id) => ({ id, name: `Room ${id}`, polygon: points })) };
    const snapshot = (tone, value = map, time = Date.now()) => send({ kind: "snapshot", data: {
      primaryFreshness: { tone }, primaryState: { capability_id: "vacuum_map", value, collected_at: new Date(time).toISOString() }
    } });
    const status = status => send({ kind: "status", status });
    const point = ts => send({ kind: "point", data: { capabilityId: "vacuum_map", value: map, ts } });
    snapshot("ready", heavy);
    await settle();
    check(document.querySelectorAll("polygon").length === 100 && document.querySelector("polygon").points.length === 2000 &&
      document.querySelector("path").getAttribute("d").split(" L ").length === 5000 &&
      document.querySelector(".robot").getBoundingClientRect().width > 0, "heavy SVG");
    check(!start.disabled, "fresh authorized start");
    const staleTime = Date.now();
    snapshot("stale", map, staleTime);
    status("connecting");
    status("open");
    await settle();
    check(start.disabled, "stale → connecting → open");
    status("live");
    check(start.disabled, "status-only recovery");
    point(staleTime);
    await settle();
    check(start.disabled, "replayed stale map");
    for (const ts of [Date.now() - 600000, Date.now() + 60000, "invalid", undefined]) {
      point(ts);
      await settle();
      check(start.disabled, `unusable timestamp ${ts}`);
    }
    point(new Date().toISOString());
    await settle();
    check(!start.disabled, "fresh map recovery");
    window.hold = true;
    start.click();
    status("denied");
    window.hold = false;
    window.release();
    await settle();
    check(start.disabled && calls.length === 0, "denied during discovery");
    snapshot("ready");
    await settle();
    window.refuse = true;
    start.click();
    await settle();
    check(start.disabled && calls.length === 0, "discovery denial");
    const deniedTime = Date.now();
    snapshot("ready", map, deniedTime);
    await settle();
    check(start.disabled, "fresh map but still denied");
    window.refuse = false;
    point(deniedTime);
    await settle();
    check(start.disabled, "replayed denied map");
    snapshot("ready");
    await settle();
    window.rejectCommand = true;
    start.click();
    await settle();
    check(start.disabled && calls.length === 1, "execution denial");
    status("open");
    start.click();
    await settle();
    check(calls.length === 1, "retry while denied");
    window.rejectCommand = false;
    point(Date.now());
    await settle();
    start.click();
    await settle();
    check(calls.length === 2 && calls.every(r => r.slotId === "vacuum" && r.commandName === "start"), "authorized recovery");
    return failures;
  });
  await page.clock.fastForward(121000);
  if (!await page.locator('[data-action="start"]').isDisabled()) failures.push("silent map expiration");
  assert.deepEqual([...errors, ...failures], []);
  console.log(`Headless Chromium ${browser.version()}: heavy SVG, freshness, denial and recovery passed`);
} finally {
  await browser.close();
}
