import type { JsonObject, SidecarEventPage, SidecarSnapshot } from "./types.js";
import { loopbackOrigin, tokenPattern, type Settings } from "./settings.js";

export class SidecarRequestError extends Error {
  constructor(readonly status: number, readonly code?: string) {
    super(`Matter sidecar request failed with HTTP ${status}`);
    this.name = "SidecarRequestError";
  }
}

export class SidecarClient {
  constructor(private readonly baseUrl: string, private readonly token: string) {
    this.baseUrl = loopbackOrigin(baseUrl);
    if (!token || !tokenPattern.test(token)) throw new Error("Dedicated Matter service credential required");
  }

  assertBinding(settings: Settings): void {
    if (settings.sidecarUrl !== this.baseUrl || settings.sidecarToken !== this.token) {
      throw new Error("Invalid Matter sidecar client binding");
    }
  }

  async snapshot(): Promise<SidecarSnapshot> {
    const value = await this.request("/v1/matter/snapshot") as Partial<SidecarSnapshot>;
    if (value.schema_version !== "piphi.matter.snapshot.v1"
      || typeof value.stream_id !== "string"
      || !Number.isInteger(value.latest_sequence)
      || !value.controller
      || typeof value.controller.identity_hash !== "string"
      || !value.controller.identity_hash
      || !Array.isArray(value.nodes)) {
      throw new Error("Invalid Matter sidecar snapshot contract");
    }
    return value as SidecarSnapshot;
  }

  async events(after: number): Promise<SidecarEventPage> {
    const value = await this.request(`/v1/matter/events?after=${after}&limit=500`) as Partial<SidecarEventPage>;
    if (value.schema_version !== "piphi.matter.events.v1"
      || typeof value.stream_id !== "string"
      || !Number.isInteger(value.latest_sequence)
      || !Number.isInteger(value.next_cursor)
      || typeof value.gap !== "boolean"
      || !Array.isArray(value.events)) {
      throw new Error("Invalid Matter sidecar event contract");
    }
    return value as SidecarEventPage;
  }

  async command(nodeId: string, endpointId: number, command: string, idempotencyKey?: string, controller?: string): Promise<JsonObject> {
    return await this.request("/v1/commands/invoke", {
      method: "POST",
      ...(idempotencyKey ? { idempotencyKey } : {}),
      body: JSON.stringify({ node_id: nodeId, endpoint_id: endpointId, command, args: {},
        ...(controller ? { target: { controller_identity_hash: controller } } : {}),
      }),
    }) as JsonObject;
  }

  async commissionables(timeoutSeconds: number): Promise<unknown[]> {
    const value = await this.request(`/v1/discovery/commissionables?timeout_seconds=${timeoutSeconds}`, {}, (timeoutSeconds + 5) * 1000);
    if (!Array.isArray(value)) throw new Error("Invalid Matter commissionables response");
    return value;
  }

  async commissionOnNetwork(setupPayload: string): Promise<JsonObject> {
    return await this.request("/v1/commission/code", {
      method: "POST",
      body: JSON.stringify({ setup_payload: setupPayload, network_only: true }),
    }, 310_000) as JsonObject;
  }

  async provisionWifi(setupPayload: string, ssid: string, credentials: string): Promise<JsonObject> {
    return await this.request("/v1/commission/wifi", {
      method: "POST",
      body: JSON.stringify({ setup_payload: setupPayload, ssid, credentials }),
    }, 310_000) as JsonObject;
  }

  async registry(): Promise<Array<{ node_id: string; endpoint_id: number; enrollment_id?: string }>> {
    const rows = await this.request("/v1/registry");
    if (!Array.isArray(rows)) throw new Error("Invalid Matter registry");
    return rows.map(({ node_id, endpoint_id, enrollment_id }) => {
      if (typeof node_id !== "string" || !node_id || !Number.isSafeInteger(endpoint_id) || endpoint_id < 1
        || (enrollment_id !== undefined && (typeof enrollment_id !== "string" || !enrollment_id.trim()))) {
        throw new Error("Invalid Matter registry entry");
      }
      return { node_id, endpoint_id, ...(enrollment_id ? { enrollment_id } : {}) };
    });
  }

  async configure(nodeId: string, endpointId: number): Promise<void> {
    const response = await this.request("/v1/configs", {
      method: "POST", body: JSON.stringify({ node_id: nodeId, endpoint_id: endpointId }),
    }) as JsonObject;
    if (response.node_id !== nodeId || response.endpoint_id !== endpointId || response.enabled !== true) {
      throw new Error("Matter configuration not confirmed");
    }
  }

  async forget(nodeId: string, endpointId: number): Promise<boolean> {
    const response = await this.request(`/v1/configs/${encodeURIComponent(nodeId)}/${endpointId}`, {
      method: "DELETE",
    }) as JsonObject;
    return response.removed === true && response.node_id === nodeId && response.endpoint_id === endpointId;
  }

  async decommissionNode(nodeId: string, reviewedEnrollment?: string): Promise<void> {
    await this.request(`/v1/nodes/${encodeURIComponent(nodeId)}/decommission`, {
      method: "POST",
      body: JSON.stringify({ confirm_node_id: nodeId, confirm_enrollment_id: reviewedEnrollment }),
    });
  }

  async preflight(): Promise<JsonObject> {
    const value = await this.request("/v1/preflight");
    if (!value || typeof value !== "object" || Array.isArray(value)
      || (value as JsonObject).schema_version !== "piphi.matter.preflight.v1") {
      throw new Error("Invalid Matter sidecar preflight contract");
    }
    return value as JsonObject;
  }

  async quiesceForBackup(): Promise<JsonObject> {
    return await this.request("/v1/admin/backup/quiesce", {
      method: "POST",
      body: JSON.stringify({ confirmation: "quiesce-matter-controller" }),
    }) as JsonObject;
  }

  async resumeAfterBackup(): Promise<JsonObject> {
    return await this.request("/v1/admin/backup/resume", { method: "POST", body: "{}" }) as JsonObject;
  }

  private async request(path: string, init: { method?: string; body?: string; idempotencyKey?: string } = {}, timeoutMs = 30_000): Promise<unknown> {
    const { method = "GET", body, idempotencyKey } = init;
    const response = await fetch(`${this.baseUrl}${path}`, {
      method,
      ...(body ? { body } : {}),
      redirect: "error",
      signal: AbortSignal.timeout(timeoutMs),
      headers: {
        ...(body ? { "content-type": "application/json" } : {}),
        ...(idempotencyKey ? { "x-piphi-idempotency-key": idempotencyKey } : {}),
        authorization: `Bearer ${this.token}`,
      },
    });
    if (!response.ok) {
      const body = await response.json().catch(() => undefined) as { error?: unknown } | undefined;
      const code = typeof body?.error === "string" && /^[a-z0-9_]{1,80}$/.test(body.error) ? body.error : undefined;
      throw new SidecarRequestError(response.status, code);
    }
    return response.status === 204 ? null : response.json();
  }

}
