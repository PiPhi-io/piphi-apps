import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { build } from "esbuild";

const bundle = await build({
  entryPoints: ["src/widget.js"], platform: "browser", format: "esm", target: "es2022",
  bundle: true, write: false, metafile: true, legalComments: "none",
});
const code = bundle.outputFiles[0].text;

test("installed asset is the standalone browser build", async () => {
  const source = JSON.parse(await readFile("package.source.json"));
  assert.deepEqual(Object.values(bundle.metafile.outputs)[0].imports, []);
  assert.equal(await readFile(source.widgets[0].entry, "utf8").then(s => s.replaceAll("\r\n", "\n")), code);
});

test("Core snapshot, stream, revocation and teardown render through the injected SDK", async t => {
  const nodes = { ".days": {}, ".count": {}, "[role=status]": {} };
  const root = { querySelector: selector => nodes[selector] };
  let request, emit, ready, stopped = 0;
  const host = {
    getContext: () => ({ localization: { locale: "en-US", direction: "rtl" } }),
    getSettings: () => ({ title: "<Agenda>", compact: true, show_location: false }),
    translate: key => key,
    subscribeState(params, callback) {
      request = params;
      emit = callback;
      return () => { stopped++; };
    },
    ready(params) { ready = params; },
  };
  const win = new EventTarget();
  win.PiPhiWidgetHost = host;
  globalThis.window = win;
  globalThis.document = { querySelector: () => root };
  t.after(() => { delete globalThis.window; delete globalThis.document; });
  await import("../assets/calendar-agenda.mjs");
  assert.deepEqual(request, { slotId: "agenda", capabilityIds: ["calendar_events"] });
  assert.equal(ready.height, 420);
  assert.match(root.innerHTML, /dir="rtl" class="compact"/);
  assert.match(root.innerHTML, /&lt;Agenda&gt;/);
  const start = new Date(Date.now() + 3600000).toISOString();
  const value = [{ start, title: "<img onerror='x'>", location: "private", calendar_name: "Work" }];
  const status = () => nodes["[role=status]"].textContent;
  const rows = () => nodes[".days"].innerHTML;
  emit({ kind: "snapshot", data: { primaryState: { capability_id: "calendar_events", value } } });
  assert.equal(status(), "live");
  assert.equal(nodes[".count"].textContent, "1");
  assert.match(rows(), /&lt;img/);
  assert.match(rows(), /Work/);
  assert.doesNotMatch(rows(), /<img|private/);
  for (const [stream, expected] of [["closed", "offline"], ["reconnecting", "reconnecting"], ["open", "live"]]) {
    emit({ kind: "status", status: stream });
    assert.equal(status(), expected);
    assert.match(rows(), /Work/);
  }
  emit({ kind: "point", data: { capabilityId: "calendar_events", value: [] } });
  assert.equal(status(), "widget.empty");
  assert.doesNotMatch(rows(), /Work/);
  emit({ kind: "point", data: { capabilityId: "calendar_events", value } });
  assert.match(rows(), /Work/);
  emit({ kind: "point", data: { capabilityId: "other", value: [] } });
  assert.match(rows(), /Work/);
  emit({ kind: "snapshot", data: {
    primaryFreshness: { tone: "stale" },
    states: [{ capability_id: "other", value: [] }, {
      capability_id: "calendar_events", value: { calendar_events: value, timezone: "Asia/Tokyo" },
    }],
  } });
  emit({ kind: "status", status: "open" });
  assert.equal(status(), "stale");
  assert.match(rows(), /Work/);
  const localTime = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Tokyo", hour: "numeric", minute: "2-digit",
  }).format(new Date(start));
  assert.ok(rows().includes(localTime));
  emit({ kind: "point", data: { capabilityId: "calendar_events", value: { calendar_events: "bad" } } });
  assert.equal(status(), "error");
  assert.doesNotMatch(rows(), /Work/);
  emit({ kind: "point", data: { capabilityId: "calendar_events", value } });
  emit({ kind: "status", status: "denied" });
  assert.equal(status(), "denied");
  assert.doesNotMatch(rows(), /Work/);
  win.dispatchEvent(new Event("pagehide"));
  win.dispatchEvent(new Event("pagehide"));
  assert.equal(stopped, 1);
});
