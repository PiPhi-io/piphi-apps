import { commandForAction, isVacuumCommand, normalizeStatus, normalizeVacuumState, pathData, polygonPoints } from "./view-model.js";
const host = window.PiPhiWidgetHost;
const root = document.querySelector("#piphi-widget-root") || document.body;
const [context, settings] = await Promise.all([host.getContext(), host.getSettings()]);
const locale = context.localization?.locale?.split("-")[0];
const messages = translations[locale] ?? translations.en;
const [title, waiting, noMap, controls] = ["title", "waiting", "no_map", "controls"]
  .map(key => messages[`widget.${key}`]);
let lifecycle = "loading", model = normalizeVacuumState({});
const selected = new Set();
root.innerHTML=`<style>:root{color-scheme:light dark;font:14px/1.4 system-ui,sans-serif}*{box-sizing:border-box}main{min-height:300px;padding:16px;color:CanvasText;background:Canvas;border-radius:18px}header{display:flex;justify-content:space-between;align-items:center;gap:12px}h2{margin:0;font-size:1.05rem}.battery{font-variant-numeric:tabular-nums}.map{position:relative;margin-top:14px;min-height:250px;border:1px solid color-mix(in srgb,CanvasText 15%,transparent);border-radius:14px;overflow:hidden;background:color-mix(in srgb,CanvasText 4%,Canvas)}svg{display:block;width:100%;height:auto;max-height:480px}.room{fill:#725be8;fill-opacity:.12;stroke:#725be8;stroke-width:.6;cursor:pointer}.room.selected{fill-opacity:.34;stroke-width:1.5}.room:focus{outline:none;stroke:#ff8c42;stroke-width:2}.path{fill:none;stroke:#18a56b;stroke-width:1;stroke-linecap:round;stroke-linejoin:round}.robot{fill:#fff;stroke:#171725;stroke-width:1.2}.dock{fill:#18a56b}.room-label{font-size:4px;fill:CanvasText;pointer-events:none}.controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}button{min-height:42px;padding:8px 13px;border-radius:999px;border:1px solid color-mix(in srgb,CanvasText 18%,transparent);background:Canvas;color:CanvasText;cursor:pointer}button:focus-visible{outline:3px solid #725be8;outline-offset:2px}button:disabled{opacity:.5;cursor:not-allowed}[role=status]{min-height:1.4em;opacity:.7}.error{color:#c94141}@media(max-width:420px){main{padding:12px}.map{min-height:200px}.controls button{flex:1 1 44%}}@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}</style><main dir="${esc(context.localization?.direction||"ltr")}"><header><h2>${esc(String(settings.title||title))}</h2><span class="battery" aria-live="polite">—%</span></header><div class="map" aria-label="Vacuum map"><svg role="img" aria-label="Vacuum floor map"></svg></div><div class="controls" aria-label="${esc(controls)}"><button data-action="start">Start</button><button data-action="pause">Pause</button><button data-action="return_home">Dock</button><button data-action="locate">Locate</button><button data-action="clean_rooms">Clean rooms</button></div><p role="status">${esc(waiting)}</p></main>`;
const svg = root.querySelector("svg"), statusNode = root.querySelector("[role=status]");
const battery = root.querySelector(".battery"), buttons = root.querySelectorAll("button[data-action]");
const binding = context.binding;
const sameDevice = other => binding?.deviceId && other?.deviceId === binding.deviceId &&
  other.configId === binding.configId && other.integrationId === binding.integrationId;
const slots = (context.bindings ?? []).filter(slot => sameDevice(slot.binding));
const bound = binding?.capabilityId === "vacuum_map" &&
  slots.some(slot => slot.id === "vacuum" && slot.binding.capabilityId === "vacuum_map");
const capabilityIds = ["vacuum_map", "vacuum_state", "battery_percent", "vacuum_position",
  "cleaning_path", "vacuum_rooms", "vacuum_error", "fan_speed"].filter(id =>
  slots.some(slot => slot.binding.capabilityId === id));
const values = new Map();
let pending = false, confirmUntil = 0, revision = 0;
let expiresAt = 0, expiryTimer, lastMapTime = 0, generation = 0;
const authorized = new Set();

function fresh() {
  return bound && lifecycle === "live" && Date.now() < expiresAt &&
    context.permissions?.includes("host.executeCommand");
}
function canControl(action) {
  return fresh() && authorized.has(action);
}
function invalidate(state) {
  clearTimeout(expiryTimer);
  expiresAt = confirmUntil = 0;
  authorized.clear();
  generation++;
  revision++;
  lifecycle = state;
}
async function discover() {
  const authority = await host.getAvailableCommands({ slotId: "vacuum" });
  if (authority?.canExecute !== true || !Array.isArray(authority.commands)) return [];
  return authority.commands.map(command => command?.id).filter(isVacuumCommand);
}
async function authorizeMap() {
  const current = ++generation;
  let commands;
  try { commands = await discover(); } catch { commands = []; }
  if (current !== generation || !fresh()) return;
  if (!commands.length) {
    invalidate("denied");
    statusNode.textContent = lifecycle;
  } else {
    for (const command of commands) authorized.add(command);
  }
  updateButtons();
}
function updateButtons() {
  for (const button of buttons) {
    button.disabled = pending || !canControl(button.dataset.action) ||
      (button.dataset.action === "clean_rooms" && !selected.size);
  }
}
for (const button of buttons) button.addEventListener("click", async () => {
  const action = button.dataset.action;
  if (pending || !canControl(action)) return;
  const before = revision;
  try {
    const request = commandForAction(action, [...selected]);
    // Sandboxed frames cannot open modal confirmation dialogs.
    if (action === "clean_rooms" && settings.confirm_room_clean !== false && Date.now() > confirmUntil) {
      confirmUntil = Date.now() + 10000;
      statusNode.textContent = "Press Clean rooms again within 10 seconds to confirm.";
      return;
    }
    confirmUntil = 0;
    pending = true;
    updateButtons();
    statusNode.textContent = "working";
    const commands = await discover();
    if (!commands.includes(action)) throw new Error("Command unavailable");
    if (revision !== before || !canControl(action)) return;
    const result = await host.executeCommand({ slotId: "vacuum", ...request });
    if (result?.ok !== true) throw new Error("Command refused");
    if (revision === before) statusNode.textContent = lifecycle;
  } catch (error) {
    if (pending && lifecycle === "live") invalidate("denied");
    if (lifecycle === "denied" || revision === before) statusNode.textContent = error?.message || "Command failed";
  } finally {
    pending = false;
    updateButtons();
  }
});

function acceptMap(reading, data, status, snapshot) {
  const raw = snapshot ? reading?.collected_at ?? reading?.received_at : reading?.ts;
  const time = typeof raw === "number" ? raw : typeof raw === "string" ? Date.parse(raw) : NaN;
  const now = Date.now();
  const tone = data?.primaryFreshness?.tone;
  // Remember rejected readings too: replaying a stale snapshot as a point
  // must not strip the host's freshness verdict.
  const newer = Number.isFinite(time) && time <= now && time > lastMapTime;
  if (newer) lastMapTime = time;
  if (data?.error) return invalidate("error");
  if (!values.has("vacuum_map")) return invalidate("offline");
  if (status && status !== "live") return invalidate(normalizeStatus(status));
  if ((snapshot && tone !== "ready") || reading?.freshness?.stale ||
      !newer || now - time >= maxAgeMs) {
    return invalidate("stale");
  }
  lifecycle = "live";
  expiresAt = time + maxAgeMs;
  clearTimeout(expiryTimer);
  expiryTimer = setTimeout(() => {
    invalidate("stale");
    updateButtons();
    statusNode.textContent = lifecycle;
  }, expiresAt - now);
  if (fresh() && !authorized.size) void authorizeMap();
}

function receive({ kind, data, status }) {
  if (kind === "snapshot" || kind === "point") {
    if (kind === "snapshot") values.clear();
    const readings = kind === "point" ? [data] : [...(data?.states ?? []), data?.primaryState];
    let mapReading;
    for (const reading of readings) {
      const id = reading?.capability_id ?? reading?.capabilityId;
      const device = reading?.deviceId ?? reading?.device_id;
      if (!capabilityIds.includes(id) || (device && device !== binding.deviceId)) continue;
      if (id === "vacuum_map") mapReading = reading;
      if (reading.found === false || reading.value == null) values.delete(id);
      else values.set(id, reading.value);
    }
    const map = values.get("vacuum_map");
    if (!map || typeof map !== "object" || Array.isArray(map)) values.delete("vacuum_map");
    if (kind === "snapshot" || mapReading) {
      acceptMap(mapReading, data, status, kind === "snapshot");
    }
  } else {
    // Stream connectivity cannot attest to the freshness of a cached map.
    if (status === "open" || status === "live") return;
    const states = { connecting: "loading", closed: "offline" };
    invalidate(normalizeStatus(states[status] ?? status ?? kind));
  }
  if (lifecycle === "denied") values.clear();
  const map = values.get("vacuum_map") ?? {};
  model = normalizeVacuumState({ ...map, ...Object.fromEntries(values), vacuum_map: map.vacuum_map ?? map });
  for (const id of selected) if (!model.rooms.some(room => room.id === id)) selected.delete(id);
  if (lifecycle !== "live" || kind === "snapshot" || ["vacuum_map", "vacuum_rooms"].includes(data?.capabilityId)) {
    revision++;
    confirmUntil = 0;
  }
  render();
}

function render() {
  updateButtons();
  battery.textContent = `${model.battery}%`;
  statusNode.classList.toggle("error", Boolean(model.error));
  statusNode.textContent = lifecycle === "live"
    ? model.error || [model.status === "unknown" ? "live" : model.status, model.fanSpeed].filter(Boolean).join(" · ")
    : lifecycle;
  svg.setAttribute("viewBox", `0 0 ${model.width} ${model.height}`);
  const rooms = model.rooms.map(room => `<g><polygon class="room ${selected.has(room.id) ? "selected" : ""}" tabindex="0" role="button" aria-label="${esc(room.name)}" aria-pressed="${selected.has(room.id)}" data-room="${esc(room.id)}" points="${polygonPoints(room.polygon)}"/><text class="room-label" x="${room.polygon[0].x}" y="${room.polygon[0].y}">${settings.show_rooms === false ? "" : esc(room.name)}</text></g>`).join("");
  const path = settings.show_path === false || !model.path.length ? "" : `<path class="path" d="${pathData(model.path)}"/>`;
  const robot = model.position ? `<circle class="robot" cx="${model.position.x}" cy="${model.position.y}" r="3"/>` : "";
  svg.innerHTML = rooms + path + robot || `<text x="50" y="50" text-anchor="middle">${esc(noMap)}</text>`;
  for (const node of svg.querySelectorAll("[data-room]")) {
    const toggle = () => {
      const id = node.dataset.room;
      if (!model.rooms.some(room => room.id === id)) return;
      revision++;
      confirmUntil = 0;
      selected.has(id) ? selected.delete(id) : selected.add(id);
      render();
    };
    node.addEventListener("click", toggle);
    node.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggle(); }
    });
  }
}
updateButtons();
if (bound) {
  try {
    const stop = await host.subscribeState({ capabilityIds }, receive);
    window.addEventListener("pagehide", () => { invalidate("offline"); return stop(); }, { once: true });
  } catch { receive({ kind: "denied" }); }
} else receive({ kind: "offline" });
await host.ready({ height: 520 });
function esc(value){return String(value).replace(/[&<>'"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"})[c]);}
