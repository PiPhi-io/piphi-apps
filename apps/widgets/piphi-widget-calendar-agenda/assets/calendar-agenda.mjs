// node_modules/piphi-network-widget-sdk/dist/client.js
function getInjectedPiPhiWidgetHost(widgetWindow) {
  const resolvedWindow = widgetWindow ?? (typeof window !== "undefined" ? window : void 0);
  if (!resolvedWindow) {
    throw new Error("The PiPhi Widget SDK requires a browser window.");
  }
  const host2 = resolvedWindow.PiPhiWidgetHost;
  if (!host2) {
    throw new Error("PiPhiWidgetHost is not available. Run this widget inside a PiPhi dashboard or create a client bridge.");
  }
  return host2;
}

// src/view-model.js
var STATUSES = /* @__PURE__ */ new Set(["loading", "live", "stale", "offline", "reconnecting", "denied", "error"]);
function normalizeStatus(value) {
  return STATUSES.has(value) ? value : "error";
}
function normalizeEvents(input, { now = /* @__PURE__ */ new Date(), days = 7, timezone: timezone2 } = {}) {
  const startWindow = now.getTime();
  const endWindow = startWindow + Math.max(1, Math.min(31, Number(days) || 7)) * 864e5;
  const day = new Intl.DateTimeFormat("sv-SE", { timeZone: timezone2 });
  const today = day.format(now);
  const lastDay = day.format(endWindow);
  return (Array.isArray(input) ? input : []).flatMap((event, index) => {
    if (!event || typeof event !== "object") return [];
    const start = parseDate(event.start), end = parseDate(event.end ?? event.start);
    if (!start || !end || end < start) return [];
    const dateOnly = isDateOnly(event.start);
    const dayKey = dateOnly ? event.start : day.format(start);
    if (dateOnly) {
      if (start.toISOString().slice(0, 10) !== dayKey || dayKey > lastDay) return [];
      if (event.end == null ? dayKey < today : end.toISOString().slice(0, 10) <= today) return [];
    } else if (end.getTime() < startWindow || start.getTime() > endWindow) return [];
    return [{ id: String(event.id ?? `${start.toISOString()}-${index}`), title: cleanText(event.title ?? event.summary ?? "Untitled event", 160), calendar: cleanText(event.calendar_name ?? event.calendar ?? "Calendar", 80), location: cleanText(event.location ?? "", 160), start, end, dayKey, dateOnly, allDay: Boolean(event.all_day ?? dateOnly), active: Boolean(event.active) }];
  }).sort((a, b) => a.dayKey.localeCompare(b.dayKey) || b.dateOnly - a.dateOnly || a.start - b.start || a.title.localeCompare(b.title));
}
function groupEvents(events2, locale2 = "en", timezone2) {
  const formatter = new Intl.DateTimeFormat(locale2, { weekday: "long", month: "short", day: "numeric", timeZone: timezone2 || void 0 });
  const calendarDay = new Intl.DateTimeFormat(locale2, { weekday: "long", month: "short", day: "numeric", timeZone: "UTC" });
  return events2.reduce((groups, event) => {
    const label = (event.dateOnly ? calendarDay : formatter).format(event.start);
    const last = groups.at(-1);
    if (last?.label === label) last.events.push(event);
    else groups.push({ label, events: [event] });
    return groups;
  }, []);
}
function formatEventTime(event, locale2 = "en", timezone2, allDayLabel = "All day") {
  if (event.allDay) return allDayLabel;
  const f = new Intl.DateTimeFormat(locale2, { hour: "numeric", minute: "2-digit", timeZone: timezone2 || void 0 });
  return `${f.format(event.start)}\u2013${f.format(event.end)}`;
}
function lifecycleMessage(status, count, labels) {
  if (status === "live" && count === 0) return labels.empty;
  if (status === "loading") return labels.waiting;
  return status;
}
function parseDate(value) {
  const parsed = value instanceof Date ? new Date(value) : new Date(String(value ?? ""));
  return Number.isFinite(parsed.getTime()) ? parsed : null;
}
function isDateOnly(value) {
  return /^\d{4}-\d{2}-\d{2}$/.test(String(value ?? ""));
}
function cleanText(value, max) {
  return String(value).replace(/[\u0000-\u001f\u007f]/g, " ").trim().slice(0, max);
}

// src/widget.js
var host = getInjectedPiPhiWidgetHost();
var root = document.querySelector("#piphi-widget-root") || document.body;
var [context, settings, defaultTitle, waiting, empty, allDay] = await Promise.all([host.getContext(), host.getSettings(), host.translate("widget.title"), host.translate("widget.waiting"), host.translate("widget.empty"), host.translate("widget.all_day")]);
var locale = context.localization?.locale || "en";
var currentStatus = "loading";
var events = [];
root.innerHTML = `<style>:root{color-scheme:light dark;font:14px/1.4 system-ui,sans-serif}*{box-sizing:border-box}main{min-height:220px;padding:18px;color:CanvasText;background:Canvas;border-radius:18px}header{display:flex;align-items:center;justify-content:space-between;gap:12px}h2{margin:0;font-size:1.05rem}.count{font-variant-numeric:tabular-nums;opacity:.65}.days{display:grid;gap:14px;margin-top:18px}.day h3{position:sticky;top:0;margin:0;padding:6px 0;background:Canvas;font-size:.82rem;text-transform:uppercase}.events{display:grid;gap:8px}.event{display:grid;grid-template-columns:minmax(82px,.35fr) 1fr;gap:12px;padding:12px;border:1px solid color-mix(in srgb,CanvasText 14%,transparent);border-inline-start:4px solid #6d5bd0;border-radius:12px}.event:focus-visible{outline:3px solid #725be8;outline-offset:2px}.time{font-variant-numeric:tabular-nums;font-weight:650}.title{font-weight:700}.meta,[role=status]{opacity:.68}.compact .event{padding:8px}.empty{padding:32px 12px;text-align:center;opacity:.7}@media(max-width:420px){main{padding:14px}.event{grid-template-columns:1fr;gap:4px}}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}}</style><main dir="${esc(context.localization?.direction || "ltr")}" class="${settings.compact ? "compact" : ""}"><header><h2>${esc(String(settings.title || defaultTitle))}</h2><span class="count" aria-live="polite">0</span></header><div class="days"></div><p role="status">${esc(waiting)}</p></main>`;
var daysNode = root.querySelector(".days");
var statusNode = root.querySelector("[role=status]");
var countNode = root.querySelector(".count");
var timezone;
var readingStatus = "loading";
function receive({ kind, status, data }) {
  if (kind === "snapshot" || kind === "point") {
    if (kind === "point" && data?.capabilityId !== "calendar_events") return;
    const state = kind === "point" ? data : data?.states?.find((row) => row?.capability_id === "calendar_events") ?? data?.primaryState;
    const value = state?.value;
    const rows = Array.isArray(value) ? value : value?.calendar_events;
    const invalid = data?.error || state?.found === false || state?.capability_id && state.capability_id !== "calendar_events" || !Array.isArray(rows);
    timezone = typeof value?.timezone === "string" ? value.timezone : void 0;
    try {
      readingStatus = invalid ? "error" : data?.primaryFreshness?.tone === "stale" ? "stale" : normalizeStatus(status ?? "live");
      events = invalid ? [] : normalizeEvents(rows, { days: settings.days, timezone });
    } catch {
      readingStatus = "error";
      events = [];
    }
    currentStatus = readingStatus;
  } else {
    const stream = { connecting: "loading", open: readingStatus, closed: "offline" };
    currentStatus = kind === "status" ? normalizeStatus(stream[status] ?? status) : "error";
  }
  if (currentStatus === "denied" || currentStatus === "error") {
    events = [];
    readingStatus = currentStatus;
  }
  render(timezone);
}
try {
  const stop = await host.subscribeState({ slotId: "agenda", capabilityIds: ["calendar_events"] }, receive);
  window.addEventListener("pagehide", () => void stop(), { once: true });
} catch {
  receive({ kind: "error" });
}
await host.ready({ height: 420 });
function render(timezone2) {
  countNode.textContent = String(events.length);
  statusNode.textContent = lifecycleMessage(currentStatus, events.length, { waiting, empty });
  if (!events.length) {
    daysNode.innerHTML = `<div class="empty">${esc(lifecycleMessage(currentStatus, 0, { waiting, empty }))}</div>`;
    return;
  }
  daysNode.innerHTML = groupEvents(events, locale, timezone2).map((group) => `<section class="day"><h3>${esc(group.label)}</h3><div class="events">${group.events.map((event) => `<article class="event" tabindex="0" aria-label="${esc(event.title)}"><div class="time">${esc(formatEventTime(event, locale, timezone2, allDay))}</div><div><div class="title">${esc(event.title)}</div><div class="meta">${esc([event.calendar, settings.show_location !== false && event.location].filter(Boolean).join(" \xB7 "))}</div></div></article>`).join("")}</div></section>`).join("");
}
function esc(value) {
  return String(value).replace(/[&<>'"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[c]);
}
