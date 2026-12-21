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

// src/topology-model.js
var MAX_NODES = 500;
var MAX_LINKS = 4e3;
function normalizeTopology(input) {
  const state = unwrapState(input);
  const source = state?.zigbee_network_topology ?? state?.topology ?? state;
  const rawNodes = Array.isArray(source?.nodes) ? source.nodes.slice(0, MAX_NODES) : [];
  const rawLinks = Array.isArray(source?.links) ? source.links.slice(0, MAX_LINKS) : [];
  const nodes = rawNodes.map(normalizeNode).filter(Boolean);
  const ids = new Set(nodes.map((node) => node.id));
  const links = rawLinks.map(normalizeLink).filter((link) => link && ids.has(link.source) && ids.has(link.target));
  return {
    nodes,
    links,
    status: cleanText(source?.status, 32) || "ok",
    collectedAt: validDate(source?.collected_at ?? source?.collectedAt),
    routesIncluded: source?.routes_included === true || source?.routesIncluded === true
  };
}
function layoutTopology(topology2, width = 760, height = 420) {
  const nodes = [...topology2.nodes].sort(compareNodes);
  if (!nodes.length) return { nodes: [], links: [] };
  const center = { x: width / 2, y: height / 2 };
  const coordinator = nodes.find((node) => node.type === "coordinator") ?? nodes[0];
  const routers = nodes.filter((node) => node !== coordinator && node.type === "router");
  const endDevices = nodes.filter((node) => node !== coordinator && node.type !== "router");
  const positions = /* @__PURE__ */ new Map([[coordinator.id, center]]);
  placeRing(routers, center, Math.min(width, height) * 0.24, positions, -Math.PI / 2);
  placeRing(endDevices, center, Math.min(width, height) * 0.43, positions, -Math.PI / 2 + 0.18);
  const positionedNodes = nodes.map((node) => ({ ...node, ...positions.get(node.id) ?? center }));
  const byId = new Map(positionedNodes.map((node) => [node.id, node]));
  const links = topology2.links.map((link) => ({ ...link, sourceNode: byId.get(link.source), targetNode: byId.get(link.target) })).filter((link) => link.sourceNode && link.targetNode);
  return { nodes: positionedNodes, links };
}
function lifecycleMessage(status, topology2, messages) {
  if (status === "loading" || status === "reconnecting") return messages.loading;
  if (status === "denied") return messages.denied;
  if (status === "error") return messages.error;
  if (!topology2.nodes.length) return messages.empty;
  if (status === "offline") return messages.offline;
  if (status === "stale") return messages.stale;
  return messages.live;
}
function normalizeLifecycle(value) {
  const status = String(value || "loading").toLowerCase();
  return ["loading", "live", "stale", "offline", "reconnecting", "denied", "error"].includes(status) ? status : "error";
}
function linkQualityTone(value) {
  if (!Number.isFinite(value)) return "unknown";
  if (value >= 170) return "strong";
  if (value >= 85) return "fair";
  return "weak";
}
function normalizeNode(node, index) {
  if (!node || typeof node !== "object") return null;
  const id = cleanText(node.id ?? node.ieee_address ?? node.ieeeAddr ?? node.network_address, 256) || `node-${index}`;
  return {
    id,
    name: cleanText(node.friendly_name ?? node.friendlyName, 128) || id,
    type: normalizeType(node.type),
    ieeeAddress: cleanText(node.ieee_address ?? node.ieeeAddr, 256),
    networkAddress: boundedNumber(node.network_address ?? node.networkAddress, 0, 65535),
    manufacturer: cleanText(node.manufacturer ?? node.manufacturerName, 128),
    model: cleanText(node.model ?? node.modelID, 128)
  };
}
function normalizeLink(link) {
  if (!link || typeof link !== "object") return null;
  const source = endpointId(link.source);
  const target = endpointId(link.target);
  if (!source || !target) return null;
  return {
    source,
    target,
    linkQuality: boundedNumber(link.link_quality ?? link.linkquality ?? link.linkQuality, 0, 255),
    depth: boundedNumber(link.depth, 0, 255),
    routes: Array.isArray(link.routes) ? link.routes.slice(0, 128).map((value) => boundedNumber(value, 0, 65535)).filter(Number.isFinite) : []
  };
}
function endpointId(value) {
  if (value && typeof value === "object") value = value.id ?? value.ieee_address ?? value.ieeeAddr ?? value.networkAddress;
  return cleanText(value, 256);
}
function unwrapState(input) {
  const primary = input?.primaryState ?? input;
  let value = primary?.state ?? primary?.value ?? primary ?? {};
  if (typeof value === "string") {
    try {
      value = JSON.parse(value);
    } catch {
      return {};
    }
  }
  if (value?.state && typeof value.state === "object") value = value.state;
  return value;
}
function normalizeType(value) {
  const type = cleanText(value, 32)?.toLowerCase();
  if (type === "coordinator" || type === "router") return type;
  return "end-device";
}
function cleanText(value, limit) {
  if (value === null || value === void 0) return "";
  return String(value).replace(/[\u0000-\u001f\u007f]/g, "").trim().slice(0, limit);
}
function boundedNumber(value, minimum, maximum) {
  const number = typeof value === "number" ? value : Number(value);
  return Number.isFinite(number) && number >= minimum && number <= maximum ? number : null;
}
function validDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}
function compareNodes(left, right) {
  const order = { coordinator: 0, router: 1, "end-device": 2 };
  return order[left.type] - order[right.type] || left.name.localeCompare(right.name);
}
function placeRing(nodes, center, radius, positions, offset) {
  nodes.forEach((node, index) => {
    const angle = offset + Math.PI * 2 * index / Math.max(nodes.length, 1);
    positions.set(node.id, { x: center.x + Math.cos(angle) * radius, y: center.y + Math.sin(angle) * radius });
  });
}

// src/widget.js
var host = getInjectedPiPhiWidgetHost();
var root = document.querySelector("#piphi-widget-root") || document.body;
var [context, settings, { bindings }, title, waiting, empty, scanLabel, scanningLabel, scanWarning, retryLabel] = await Promise.all([
  host.getContext(),
  host.getSettings(),
  host.getBindings(),
  host.translate("widget.title"),
  host.translate("widget.waiting"),
  host.translate("widget.empty"),
  host.translate("widget.scan"),
  host.translate("widget.scanning"),
  host.translate("widget.scan_warning"),
  host.translate("widget.retry")
]);
var slotId = bindings.find((slot) => slot.role === "bridge")?.id;
var subscriptionRevision = 0;
var topology = normalizeTopology({});
var lifecycle = "loading";
var selectedId = null;
var working = false;
var zoom = 1;
var panX = 0;
var panY = 0;
var drag = null;
root.innerHTML = `
  <main class="network-map" dir="${escapeHtml(context.localization?.direction || "ltr")}">
    <header class="map-header">
      <div>
        <h2>${escapeHtml(String(settings.title || title))}</h2>
        <p class="summary" aria-live="polite">${escapeHtml(waiting)}</p>
      </div>
      <button class="scan-button" type="button" aria-describedby="scan-warning">${escapeHtml(scanLabel)}</button>
    </header>
    <p id="scan-warning" class="scan-warning">${escapeHtml(scanWarning)}</p>
    <div class="toolbar" aria-label="Map controls">
      <button type="button" data-map-action="zoom-in" aria-label="Zoom in">+</button>
      <button type="button" data-map-action="zoom-out" aria-label="Zoom out">\u2212</button>
      <button type="button" data-map-action="reset">Reset</button>
      <span class="legend"><i class="coordinator"></i>Coordinator <i class="router"></i>Router <i class="end-device"></i>End device</span>
    </div>
    <div class="map-stage">
      <svg class="topology" viewBox="0 0 760 420" role="img" aria-label="Zigbee network topology"></svg>
      <div class="state-panel" role="status"></div>
    </div>
    <aside class="inspector" aria-live="polite" hidden></aside>
  </main>`;
var svg = root.querySelector(".topology");
var summary = root.querySelector(".summary");
var statusPanel = root.querySelector(".state-panel");
var inspector = root.querySelector(".inspector");
var scanButton = root.querySelector(".scan-button");
root.querySelector(".toolbar").addEventListener("click", (event) => {
  const action = event.target.closest("button")?.dataset.mapAction;
  if (!action) return;
  if (action === "zoom-in") zoom = Math.min(2.5, zoom + 0.2);
  if (action === "zoom-out") zoom = Math.max(0.55, zoom - 0.2);
  if (action === "reset") [zoom, panX, panY] = [1, 0, 0];
  applyViewport();
});
svg.addEventListener("wheel", (event) => {
  event.preventDefault();
  zoom = Math.max(0.55, Math.min(2.5, zoom + (event.deltaY < 0 ? 0.12 : -0.12)));
  applyViewport();
}, { passive: false });
svg.addEventListener("pointerdown", (event) => {
  if (event.target.closest(".node")) return;
  drag = { x: event.clientX, y: event.clientY, panX, panY };
  svg.setPointerCapture(event.pointerId);
});
svg.addEventListener("pointermove", (event) => {
  if (!drag) return;
  panX = drag.panX + (event.clientX - drag.x) / zoom;
  panY = drag.panY + (event.clientY - drag.y) / zoom;
  applyViewport();
});
svg.addEventListener("pointerup", () => {
  drag = null;
});
if (slotId) {
  scanButton.addEventListener("click", scanNetwork);
  const stop = await host.subscribeState({ slotId, capabilityIds: ["zigbee_network_topology"] }, onState);
  window.addEventListener("pagehide", stop, { once: true });
} else {
  lifecycle = "denied";
  scanButton.disabled = true;
}
render();
await host.ready({ height: 520 });
function onState(event) {
  subscriptionRevision++;
  if (event.kind === "snapshot" || event.kind === "point") {
    applyState(event.data, event.status);
  } else {
    lifecycle = normalizeLifecycle(event.status || event.kind);
  }
  render();
}
function applyState(data, status) {
  const freshness = data?.primaryState?.freshness;
  const stale = freshness?.stale || freshness?.state === "stale";
  lifecycle = normalizeLifecycle(status || "live");
  if (lifecycle === "live") lifecycle = data?.error ? "error" : stale ? "stale" : "live";
  if (!data?.error) topology = normalizeTopology(data);
}
async function scanNetwork() {
  if (working) return;
  const revision = subscriptionRevision;
  working = true;
  scanButton.disabled = true;
  scanButton.textContent = scanningLabel;
  summary.textContent = scanWarning;
  try {
    const result = await host.executeCommand({
      slotId,
      commandName: "refresh_network_map",
      args: { routes: settings.include_routes === true }
    });
    if (revision !== subscriptionRevision) return;
    const data = result?.topology ?? await host.getCapabilityState({ slotId, forceRefresh: true });
    if (revision === subscriptionRevision) applyState(data);
  } catch (error) {
    if (revision !== subscriptionRevision) return;
    lifecycle = "error";
    summary.textContent = safeError(error);
  } finally {
    working = false;
    scanButton.disabled = false;
    scanButton.textContent = lifecycle === "error" ? retryLabel : scanLabel;
    render();
    scanButton.focus();
  }
}
function render() {
  const message = lifecycleMessage(lifecycle, topology, {
    loading: waiting,
    empty,
    denied: "The widget does not have access to this bridge.",
    error: "The network map could not be loaded.",
    offline: "The bridge is offline. Last known map shown.",
    stale: "This map may be out of date.",
    live: `${topology.nodes.length} devices \xB7 ${topology.links.length} links`
  });
  summary.textContent = message;
  statusPanel.textContent = topology.nodes.length ? "" : message;
  statusPanel.hidden = topology.nodes.length > 0;
  svg.hidden = topology.nodes.length === 0;
  if (!topology.nodes.length) {
    inspector.hidden = true;
    return;
  }
  const layout = layoutTopology(topology);
  svg.innerHTML = `<g class="viewport"><g class="links">${layout.links.map(renderLink).join("")}</g><g class="nodes">${layout.nodes.map(renderNode).join("")}</g></g>`;
  applyViewport();
  svg.querySelectorAll(".node").forEach((node) => {
    node.addEventListener("click", () => selectNode(node.dataset.nodeId));
    node.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectNode(node.dataset.nodeId);
      }
    });
    node.addEventListener("dblclick", () => void host.activateInteraction("topology-details"));
  });
  if (selectedId) selectNode(selectedId, false);
}
function renderLink(link) {
  const quality = Number.isFinite(link.linkQuality) ? link.linkQuality : null;
  const label = settings.show_link_quality !== false && quality !== null ? `<text x="${(link.sourceNode.x + link.targetNode.x) / 2}" y="${(link.sourceNode.y + link.targetNode.y) / 2 - 5}">${quality}</text>` : "";
  return `<g class="link ${linkQualityTone(quality)}"><line x1="${link.sourceNode.x}" y1="${link.sourceNode.y}" x2="${link.targetNode.x}" y2="${link.targetNode.y}" />${label}</g>`;
}
function renderNode(node) {
  const role = node.type === "end-device" ? "End device" : capitalize(node.type);
  const selected = node.id === selectedId ? " selected" : "";
  return `<g class="node ${node.type}${selected}" transform="translate(${node.x} ${node.y})" tabindex="0" role="button" data-node-id="${escapeHtml(node.id)}" aria-label="${escapeHtml(`${node.name}, ${role}`)}"><circle r="19"></circle><text class="glyph" y="5">${node.type === "coordinator" ? "C" : node.type === "router" ? "R" : "E"}</text><text class="node-label" y="35">${escapeHtml(node.name)}</text></g>`;
}
function selectNode(id, focus = true) {
  const node = topology.nodes.find((candidate) => candidate.id === id);
  if (!node) return;
  selectedId = id;
  svg.querySelectorAll(".node").forEach((element) => element.classList.toggle("selected", element.dataset.nodeId === id));
  const identifier = settings.show_identifiers === true ? `<dt>Identifier</dt><dd>${escapeHtml(node.ieeeAddress || String(node.networkAddress ?? "Unknown"))}</dd>` : "";
  inspector.innerHTML = `<div><strong>${escapeHtml(node.name)}</strong><span>${escapeHtml(node.type === "end-device" ? "End device" : capitalize(node.type))}</span></div><dl>${identifier}<dt>Manufacturer</dt><dd>${escapeHtml(node.manufacturer || "Unknown")}</dd><dt>Model</dt><dd>${escapeHtml(node.model || "Unknown")}</dd></dl>`;
  inspector.hidden = false;
  if (focus) inspector.scrollIntoView({ block: "nearest" });
}
function applyViewport() {
  const viewport = svg.querySelector(".viewport");
  if (viewport) viewport.setAttribute("transform", `translate(${panX} ${panY}) scale(${zoom})`);
}
function safeError(error) {
  return String(error?.message || "The scan failed. Check the bridge and try again.").replace(/[\u0000-\u001f\u007f]/g, "").slice(0, 240);
}
function capitalize(value) {
  return String(value).replace(/^./, (letter) => letter.toUpperCase());
}
function escapeHtml(value) {
  return String(value).replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[character]);
}
