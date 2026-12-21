import { buildCoreEventPayload, buildRuntimeAuthHeaders } from "piphi-runtime-kit-node";
import type { CoreBinding, EndpointConfig, ProjectedEntity } from "./types.js";
import type { Settings } from "./settings.js";

export interface CoreDeliverySettings {
  baseUrl?: string;
  endpoint?: string;
  eventEndpoint?: string;
  containerId?: string;
  token?: string;
}

export class CoreClient {
  constructor(private readonly settings: CoreDeliverySettings) {}

  assertBinding(runtime: Settings): void {
    const { baseUrl, endpoint, eventEndpoint, containerId, token } = this.settings;
    if (baseUrl !== runtime.coreBaseUrl || endpoint !== runtime.telemetryEndpoint || eventEndpoint !== runtime.eventEndpoint
      || token !== runtime.coreToken || containerId !== runtime.coreContainerId) {
      throw new Error("Invalid Matter Core client binding");
    }
  }

  async singleOwner(hash: string, nodeId: string, endpoints: EndpointConfig[]): Promise<boolean> {
    const { baseUrl, containerId, token } = this.settings;
    if (!baseUrl || !containerId || !token || !endpoints.length) return false;
    const url = new URL("/api/v2/integrations/config/fetch/all/by/container/internal", baseUrl);
    url.searchParams.set("container_id", containerId);
    const response = await fetch(url, {
      signal: AbortSignal.timeout(10_000), redirect: "error",
      headers: buildRuntimeAuthHeaders({ containerId, internalToken: token }),
    });
    if (!response.ok) return false;
    const rows = await response.json();
    if (!Array.isArray(rows)) return false;
    const owners = new Set<string>();
    const remaining = new Set(endpoints);
    for (const row of rows) {
      const config = row?.config_data;
      if (!config?.controller_identity_hash || !config.node_id) return false;
      if (config.controller_identity_hash !== hash || config.node_id !== nodeId) continue;
      const endpoint = endpoints.find((item) => item.endpoint_id === config.endpoint_id);
      if (!endpoint?.core || !remaining.delete(endpoint) || row.active !== true
        || typeof row.user_uuid !== "string" || !row.user_uuid.trim()
        || row.container_id !== containerId || endpoint.core.container_id !== containerId
        || row.integration_id !== endpoint.core.integration_id || row.config_id !== endpoint.core.config_id) return false;
      owners.add(row.user_uuid);
    }
    return remaining.size === 0 && owners.size === 1;
  }

  async telemetry(entity: ProjectedEntity): Promise<"delivered" | "not_configured"> {
    if (!this.settings.endpoint || !this.settings.containerId || !this.settings.token) return "not_configured";
    const response = await fetch(this.settings.endpoint, {
      method: "POST",
      redirect: "error",
      signal: AbortSignal.timeout(10_000),
      headers: {
        "content-type": "application/json",
        ...buildRuntimeAuthHeaders({
          containerId: this.settings.containerId,
          internalToken: this.settings.token ?? null,
        }),
      },
      body: JSON.stringify({ device_id: entity.device_id, timestamp: new Date().toISOString(), metrics: entity.state }),
    });
    if (!response.ok) throw new Error(`PiPhi Core telemetry delivery failed with HTTP ${response.status}`);
    return "delivered";
  }

  async stateChanged(entity: ProjectedEntity, previousState: ProjectedEntity["state"], binding?: CoreBinding, eventId?: string): Promise<"delivered" | "not_configured"> {
    if (!this.settings.eventEndpoint || !this.settings.containerId || !this.settings.token || binding?.container_id !== this.settings.containerId) return "not_configured";
    const event = buildCoreEventPayload({
      eventType: "device.state_changed",
      ...(eventId ? { eventId } : {}),
      integrationId: binding.integration_id,
      configId: binding.config_id,
      containerId: this.settings.containerId,
      deviceId: entity.device_id,
      source: "integration",
      severity: "info",
      payload: { entity_id: entity.id, previous: previousState, current: entity.state },
    });
    const response = await fetch(this.settings.eventEndpoint, {
      method: "POST",
      redirect: "error",
      signal: AbortSignal.timeout(10_000),
      headers: {
        "content-type": "application/json",
        ...buildRuntimeAuthHeaders({
          containerId: this.settings.containerId,
          internalToken: this.settings.token ?? null,
        }),
      },
      // The SDK builds camelCase identifiers, while Core's EventIngestRequest uses snake_case.
      body: JSON.stringify({
        event_id: event.eventId, integration_id: event.integrationId, config_id: event.configId,
        container_id: event.containerId, device_id: event.deviceId, type: event.type,
        ts: event.ts, severity: event.severity, transport: event.transport, data: event.data,
      }),
    });
    if (!response.ok) throw new Error(`PiPhi Core event delivery failed with HTTP ${response.status}`);
    return "delivered";
  }
}
