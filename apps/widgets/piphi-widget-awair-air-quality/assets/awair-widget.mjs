// ../agenda-ses_d794a5ffcffdAZTk9Pm53QoL32/node_modules/piphi-network-widget-sdk/dist/client.js
function getInjectedPiPhiWidgetHost(widgetWindow) {
  const resolvedWindow = widgetWindow ?? (typeof window !== "undefined" ? window : void 0);
  if (!resolvedWindow) {
    throw new Error("The PiPhi Widget SDK requires a browser window.");
  }
  const host = resolvedWindow.PiPhiWidgetHost;
  if (!host) {
    throw new Error("PiPhiWidgetHost is not available. Run this widget inside a PiPhi dashboard or create a client bridge.");
  }
  return host;
}

// src/widget.ts
var MAX_AGE = 12e4;
var DELAYED = /* @__PURE__ */ new Set([
  "stale",
  "retained",
  "offline",
  "unavailable",
  "disconnected",
  "error",
  "critical",
  "warning",
  "loading",
  "unconfigured",
  "last-payload"
]);
function delayed(status) {
  if (typeof status === "string") return DELAYED.has(status.trim().toLowerCase());
  if (!status || typeof status !== "object") return false;
  const { stale, state, severity, tone } = status;
  return stale === true || [state, severity, tone].some((value) => typeof value === "string" && DELAYED.has(value.trim().toLowerCase()));
}
function numeric(value) {
  return (typeof value === "number" || typeof value === "string" && value.trim() !== "") && Number.isFinite(Number(value));
}
var METRICS = [
  ["co2", "CO\u2082", "ppm"],
  ["pm25", "PM2.5", "\xB5g/m\xB3"],
  ["voc", "VOC", "ppb"],
  ["temperature", "Temperature", "\xB0"],
  ["humidity", "Humidity", "%"]
];
function scoreBand(raw) {
  const score = Number(raw);
  if (!numeric(raw)) return { label: "Waiting for data", tone: "unknown" };
  if (score >= 90) return { label: "Excellent", tone: "excellent" };
  if (score >= 80) return { label: "Good", tone: "good" };
  if (score >= 60) return { label: "Fair", tone: "fair" };
  return { label: "Needs attention", tone: "poor" };
}
function formatReading(reading, fallbackUnit = "") {
  if (!reading || !numeric(reading.value)) return "\u2014";
  const value = numeric(reading.display) ? reading.display : reading.value;
  const display = new Intl.NumberFormat(void 0, { maximumFractionDigits: 1 }).format(Number(value));
  const unit = reading.unit || fallbackUnit;
  return unit ? `${display} ${unit}` : display;
}
function statesFromEvent(event, fallbackSlotId) {
  const rows = event?.kind === "snapshot" ? Array.isArray(event.data?.states) ? event.data.states : [] : event?.kind === "point" && event.data ? [event.data] : [];
  return rows.flatMap((row) => {
    if (!row) return [];
    const id = String(row?.slotId ?? row?.slot_id ?? row?.capabilityId ?? row?.capability_id ?? fallbackSlotId ?? "").trim();
    if (!id) return [];
    const threshold = row.freshness?.threshold_seconds;
    return [{
      id,
      reading: {
        value: row.found === false ? void 0 : row.value,
        display: row.displayValue ?? row.display_value,
        unit: row.unit,
        collectedAt: row.collected_at ?? row.collectedAt ?? row.ts,
        maxAge: typeof threshold === "number" && threshold > 0 ? Math.min(MAX_AGE, threshold * 1e3) : MAX_AGE,
        retained: row.retained === true || row.stale === true || row.available === false || delayed(row.status) || delayed(row.source) || delayed(row.freshness) || event.retained === true || event.kind === "snapshot" && (event.data.retained === true || event.data.configured === false || !!event.data.error || id === (event.data.primaryCapabilityId ?? fallbackSlotId) && delayed(event.data.primaryFreshness))
      }
    }];
  });
}
function escapeHtml(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}
function sourceTime(value) {
  if (numeric(value)) {
    const time = Number(value);
    return time < 1e12 ? time * 1e3 : time;
  }
  return typeof value === "string" ? Date.parse(value) : NaN;
}
var CSS = `<style>
  .awair { container-type: inline-size; display:grid; gap:12px; color:var(--piphi-widget-text,#172033); }
  .awair__hero { display:grid; grid-template-columns:auto 1fr; gap:14px; align-items:center; padding:14px; border:1px solid var(--piphi-widget-border,color-mix(in srgb,currentColor 14%,transparent)); border-radius:var(--piphi-widget-radius,16px); background:var(--piphi-widget-surface,color-mix(in srgb,currentColor 5%,transparent)); }
  .awair__score { display:grid; place-items:center; width:76px; height:76px; border-radius:50%; font-size:1.75rem; font-weight:800; background:color-mix(in srgb,var(--awair-tone,#14b8a6) 16%,transparent); color:var(--awair-tone,#0f766e); }
  .awair[data-tone="fair"] { --awair-tone:#d97706; } .awair[data-tone="poor"] { --awair-tone:#dc2626; } .awair[data-tone="unknown"] { --awair-tone:#64748b; }
  .awair__eyebrow,.awair__status { margin:0; color:var(--piphi-widget-text-muted,#64748b); font-size:.72rem; font-weight:700; }
  .awair__title { margin:3px 0; font-size:1.08rem; }
  .awair__metrics { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
  .awair__metric { min-width:0; padding:10px; border:1px solid var(--piphi-widget-border,color-mix(in srgb,currentColor 12%,transparent)); border-radius:12px; background:transparent; color:inherit; text-align:left; font:inherit; cursor:pointer; }
  .awair__metric:hover,.awair__metric:focus-visible { border-color:var(--awair-tone,#14b8a6); }
  .awair__metric span { display:block; color:var(--piphi-widget-text-muted,#64748b); font-size:.68rem; }
  .awair__metric strong { display:block; margin-top:4px; overflow:hidden; text-overflow:ellipsis; font-size:.95rem; }
  .awair__message { margin:0; padding:12px; border-radius:12px; background:color-mix(in srgb,#dc2626 10%,transparent); color:#b91c1c; font-size:.82rem; }
  .awair__skeleton { min-height:150px; border-radius:16px; background:linear-gradient(100deg,transparent 20%,color-mix(in srgb,currentColor 9%,transparent) 40%,transparent 60%); background-size:220% 100%; animation:awair-shimmer 1.4s infinite; }
  @container (max-width:340px) { .awair__metrics { grid-template-columns:repeat(2,minmax(0,1fr)); } }
  @container (max-width:230px) { .awair__hero { grid-template-columns:1fr; } .awair__score { width:60px; height:60px; font-size:1.35rem; } .awair__metrics { grid-template-columns:1fr; } }
  @keyframes awair-shimmer { to { background-position:-220% 0; } }
  @media (prefers-reduced-motion:reduce) { .awair__skeleton { animation:none; } }
</style>`;
function mountAwairWidget(root, host) {
  const readings = /* @__PURE__ */ new Map();
  const latestSource = /* @__PURE__ */ new Map();
  const subscriptions = [];
  let generation = 0;
  let disposed = false;
  let expiry;
  const bound = /* @__PURE__ */ new Set();
  let phase = "loading";
  let message = "";
  const height = () => Math.max(180, root.scrollHeight || 180);
  const render = () => {
    clearTimeout(expiry);
    const current = generation;
    const focused = root.querySelector("[data-target]:focus")?.dataset.target;
    if (phase === "loading") {
      root.innerHTML = `${CSS}<section class="awair" aria-label="Awair air quality" aria-busy="true"><div class="awair__skeleton" aria-label="Loading air-quality readings"></div></section>`;
      return;
    }
    if (phase === "error") {
      root.innerHTML = `${CSS}<section class="awair" aria-label="Awair air quality"><p class="awair__message" role="alert">${escapeHtml(message)}</p></section>`;
      return;
    }
    const now = Date.now();
    let nextExpiry = Infinity;
    const fresh = /* @__PURE__ */ new Set();
    for (const [id, reading] of readings) {
      const time = sourceTime(reading.collectedAt);
      const expires = time + (reading.maxAge ?? MAX_AGE);
      if (reading.retained || !numeric(reading.value) || !(time <= now && now <= expires)) continue;
      fresh.add(id);
      nextExpiry = Math.min(nextExpiry, Math.floor(expires) + 1);
    }
    if (Number.isFinite(nextExpiry)) expiry = setTimeout(render, Math.ceil(nextExpiry - now));
    const score = readings.get("score");
    const complete = fresh.has("score") && [...bound].every((id) => fresh.has(id));
    const band = complete ? scoreBand(score?.value) : { label: "Awair score", tone: "unknown" };
    const scoreText = escapeHtml(formatReading(score));
    const scoreStatus = fresh.has("score") ? "" : numeric(score?.value) ? "Last known score \xB7 " : "Score unavailable \xB7 ";
    const summary = complete ? "Recent readings" : `${scoreStatus}updates delayed`;
    const metricButtons = METRICS.map(([id, label, unit]) => {
      const value = escapeHtml(formatReading(readings.get(id), unit));
      const note = fresh.has(id) ? "" : value === "\u2014" ? "Unavailable" : "Last known";
      return `<button class="awair__metric" type="button" data-target="${id}" aria-label="View ${label} details: ${note ? note + " " : ""}${value}"><span>${label}</span>${note ? `<span>${note}</span>` : ""}<strong>${value}</strong></button>`;
    }).join("");
    const emptyMessage = phase === "empty" ? `<p class="awair__message" role="status">No readings are available yet. Check the device connection and refresh.</p>` : "";
    root.innerHTML = `${CSS}<section class="awair" data-tone="${band.tone}" aria-label="Awair air quality">
      <div class="awair__hero"><div class="awair__score" aria-label="${scoreStatus || "Air quality score "}${scoreText}">${scoreText}</div><div><p class="awair__eyebrow">Awair Element</p><h2 class="awair__title">${band.label}</h2><p class="awair__status" role="status">${summary}</p></div></div>
      ${emptyMessage}<div class="awair__metrics">${metricButtons}</div>
    </section>`;
    if (focused) root.querySelector(`[data-target="${focused}"]`)?.focus({ preventScroll: true });
    root.querySelectorAll("[data-target]").forEach((element) => element.addEventListener("click", () => {
      if (current !== generation) return;
      void host.activateInteraction(String(element.dataset.target)).catch((error) => {
        if (current !== generation) return;
        phase = "error";
        message = error instanceof Error ? error.message : "Unable to open air-quality details.";
        render();
      });
    }));
    queueMicrotask(() => {
      if (current === generation) void host.setHeight(height());
    });
  };
  const connect = async (next) => {
    if (disposed) return;
    const current = ++generation;
    phase = "loading";
    render();
    for (const unsubscribe of subscriptions.splice(0)) await unsubscribe().catch(() => void 0);
    if (current !== generation) return;
    readings.clear();
    latestSource.clear();
    bound.clear();
    const bindings = next.bindings ?? [];
    for (const slot of bindings) bound.add(slot.id);
    if (!bindings.length) {
      phase = "empty";
      render();
      await host.ready({ height: height() });
      return;
    }
    try {
      for (const slot of bindings) {
        const unsubscribe = await host.subscribeState({ slotId: slot.id }, (event) => {
          if (current !== generation) return;
          const previous = readings.get(slot.id);
          if (previous && (event?.kind === "error" || event?.kind === "status" && delayed(event.status ?? event.data?.status))) {
            previous.retained = true;
          }
          if (event?.kind === "error") {
            phase = "error";
            message = event.error?.message || "Readings are unavailable.";
          } else {
            const rows = statesFromEvent(event, slot.id);
            if (!rows.length && event?.kind === "snapshot" && previous) previous.retained = true;
            for (const { id, reading } of rows) {
              const time = sourceTime(reading.collectedAt);
              const latest = latestSource.get(id);
              const prior = readings.get(id);
              const now = Date.now();
              if (latest !== void 0 && time < latest) continue;
              if (time > now || now - time > (reading.maxAge ?? MAX_AGE) || time === latest && prior?.retained) {
                reading.retained = true;
              }
              const priorTime = sourceTime(prior?.collectedAt);
              if (reading.retained && priorTime <= now && time < priorTime) continue;
              if (!reading.retained && numeric(reading.value) && Number.isFinite(time)) latestSource.set(id, time);
              readings.set(id, reading);
              bound.add(id);
            }
            phase = readings.size ? "ready" : "empty";
          }
          render();
        });
        if (current !== generation) {
          await unsubscribe().catch(() => void 0);
          return;
        }
        subscriptions.push(unsubscribe);
      }
      await host.ready({ height: height() });
    } catch (error) {
      if (current !== generation) return;
      phase = "error";
      message = error instanceof Error ? error.message : "Unable to load air-quality readings.";
      render();
      await host.ready({ height: height() });
    }
  };
  render();
  const unsubscribeBootstrap = host.subscribe((next) => void connect(next));
  return async () => {
    if (disposed) return;
    disposed = true;
    generation++;
    clearTimeout(expiry);
    unsubscribeBootstrap();
    for (const unsubscribe of subscriptions.splice(0)) await unsubscribe().catch(() => void 0);
  };
}
if (typeof window !== "undefined" && typeof document !== "undefined" && window.PiPhiWidgetHost) {
  const root = document.getElementById("piphi-widget-root");
  if (root) mountAwairWidget(root, getInjectedPiPhiWidgetHost(window));
}
export {
  formatReading,
  mountAwairWidget,
  scoreBand,
  statesFromEvent
};
