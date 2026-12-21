import Fastify, { type FastifyInstance } from "fastify";
import { isCommand, projectNodes } from "./capabilities.js";
import { registerCoreAuthorization } from "./authorization.js";
import { uuid } from "./settings.js";
import type { ConfigStore } from "./config-store.js";
import type { Reconciler } from "./reconciler.js";
import { SidecarRequestError, type SidecarClient } from "./sidecar-client.js";
import { publicErrorCode, redact } from "./redaction.js";
import type { CoreBinding, JsonObject } from "./types.js";

interface ConfigBody extends Partial<CoreBinding> {
  controller_identity_hash: string; node_id: string; endpoint_id: number; alias?: string; enabled?: boolean; id?: string;
}
function validIdentity(body: ConfigBody | undefined): body is ConfigBody {
  return typeof body?.controller_identity_hash === "string" && !!body.controller_identity_hash.trim()
    && typeof body.node_id === "string" && !!body.node_id.trim()
    && Number.isSafeInteger(body.endpoint_id) && body.endpoint_id >= 1;
}
interface CommandBody extends JsonObject { command?: string; node_id?: string; endpoint_id?: number; entity_id?: string }
interface CommissionBody { setup_payload?: string; network_only?: boolean }
interface WifiCommissionBody { setup_payload?: string; ssid?: string; credentials?: string }
interface LeaveBody { confirm_node_id?: string; controller_identity_hash?: string; confirm_enrollment_id?: string }

export function createApp(reconciler: Reconciler, sidecar: SidecarClient, configs: ConfigStore, options: {
  allowUnauthenticatedForTests?: boolean;
  allowMutations?: boolean;
} = {}): FastifyInstance {
  const app = Fastify({ logger: process.env.NODE_ENV !== "test" && process.env.NODE_TEST_CONTEXT === undefined });
  const runtime = registerCoreAuthorization(app, options.allowUnauthenticatedForTests);
  // Keep config writes and authority changes from racing an in-flight command.
  let mutating = false;
  app.addHook("onRoute", route => {
    if (route.method !== "POST" || !["/config", "/deconfigure", "/command", "/nodes/:nodeId/decommission",
      "/commissioning/code", "/commissioning/wifi"].includes(route.url)) return;
    const handler = route.handler;
    route.handler = async function (request, reply) {
      if (mutating) return reply.code(409).send({ ok: false, error: "matter_operation_in_progress" });
      mutating = true;
      // The peer can disconnect before the handler settles, skipping onResponse.
      try { return await handler.call(this, request, reply); }
      finally { mutating = false; }
    };
  });

  app.addHook("onReady", async () => {
    const identity = runtime();
    if (identity) sidecar.assertBinding(identity);
    await reconciler.start(identity);
  });
  app.addHook("onClose", async () => reconciler.stop());
  app.get("/health", async (_request, reply) => {
    const status = reconciler.status();
    const ok = status.connected && status.stream_id !== null;
    return reply.code(ok ? 200 : 503).send(redact({ ok, ready: ok, dependencies: { matter_sidecar: status.connected }, reconciliation: status }));
  });
  app.get("/entities", async () => ({ entities: reconciler.entities() }));
  app.get("/state", async () => ({ sampled_at: new Date().toISOString(), entities: reconciler.entities().map(({ id, device_id, state }) => ({ id, device_id, state })) }));
  app.post("/telemetry", async () => ({ results: await reconciler.deliverTelemetry() }));
  app.get("/events", async () => ({ cursor: reconciler.status().cursor, contract: "Cursor loss triggers a full authenticated sidecar snapshot before streaming resumes." }));
  app.get("/diagnostics", async () => ({
    schema_version: "piphi.matter.parent.diagnostics.v1",
    reconciliation: reconciler.status(),
    configured_endpoint_count: configs.list().length,
    entities: reconciler.entities().map((entity) => ({
      id: entity.id,
      device_id: entity.device_id,
      connected: entity.state.connected,
      capabilities: entity.capabilities,
      available_commands: entity.available_commands,
    })),
    transport: {
      authenticated: true,
      snapshot_schema: "piphi.matter.snapshot.v1",
      events_schema: "piphi.matter.events.v1",
    },
    supported_scope: {
      transports: ["ethernet", "wifi_on_network"],
      device_features: ["on_off"],
      experimental: ["ble"],
      excluded: ["thread"],
    },
  }));
  app.get("/repairs", async () => {
    const status = reconciler.status();
    const issues = [];
    if (!status.connected) {
      issues.push({
        id: "matter_sidecar_unavailable",
        severity: "error",
        summary: "The managed Matter controller is unavailable.",
        action: "Check the sidecar health, authentication token, and host-network listener before retrying.",
      });
    } else if (!status.stream_id) {
      issues.push({
        id: "matter_event_stream_not_initialized",
        severity: "warning",
        summary: "Matter state has not completed its first snapshot reconciliation.",
        action: "Wait for reconciliation or restart the parent integration if this persists.",
      });
    }
    if (status.delivery_error) {
      issues.push({
        id: "matter_core_delivery_failed",
        severity: "warning",
        summary: "Matter state is reconciled locally but delivery to PiPhi Core failed.",
        action: "Check Core availability and the runtime container/token credentials; device control can remain available.",
      });
    }
    return { schema_version: "piphi.matter.repairs.v1", issues };
  });
  app.get("/preflight", async () => redact(await sidecar.preflight()));
  app.post<{ Body: { confirmation?: string } }>("/backup/quiesce", async (request, reply) => {
    if (request.body?.confirmation !== "quiesce-matter-controller") {
      return reply.code(400).send({ ok: false, error: "backup_quiesce_confirmation_required" });
    }
    return reply.code(202).send(await sidecar.quiesceForBackup());
  });
  app.post("/backup/resume", async () => {
    const result = await sidecar.resumeAfterBackup();
    await reconciler.fullSnapshot();
    return result;
  });
  app.get<{ Querystring: { timeout_seconds?: string } }>("/commissioning/commissionables", async (request, reply) => {
    const timeoutSeconds = Number(request.query.timeout_seconds ?? 10);
    if (!Number.isInteger(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 60) {
      return reply.code(400).send({ ok: false, error: "timeout_seconds_must_be_between_1_and_60" });
    }
    return { commissionables: redact(await sidecar.commissionables(timeoutSeconds)) };
  });
  app.post<{ Body: CommissionBody }>("/commissioning/code", async (request, reply) => {
    const setupPayload = request.body?.setup_payload?.trim() ?? "";
    if (!setupPayload) return reply.code(400).send({ ok: false, error: "setup_payload_required" });
    if (request.body?.network_only !== true) {
      return reply.code(400).send({
        ok: false,
        error: "network_only_required",
        message: "This release supports only Matter devices already reachable on Ethernet or Wi-Fi.",
      });
    }
    const result = await sidecar.commissionOnNetwork(setupPayload);
    await reconciler.fullSnapshot();
    return reply.code(201).send({
      ok: true,
      node_id: result.node_id ?? null,
      reconciled_entity_count: reconciler.entities().length,
    });
  });
  app.post<{ Body: WifiCommissionBody }>("/commissioning/wifi", async (request, reply) => {
    const setupPayload = request.body?.setup_payload?.trim() ?? "";
    const ssid = request.body?.ssid ?? "";
    const credentials = request.body?.credentials ?? "";
    if (!setupPayload) return reply.code(400).send({ ok: false, error: "setup_payload_required" });
    if (!ssid || !credentials) {
      return reply.code(400).send({ ok: false, error: "wifi_credentials_required" });
    }
    const preflight = await sidecar.preflight();
    if (preflight.ready_for_ble_wifi !== true) {
      return reply.code(503).send({ ok: false, error: "matter_ble_wifi_unavailable" });
    }
    const result = await sidecar.provisionWifi(setupPayload, ssid, credentials);
    await reconciler.fullSnapshot();
    return reply.code(201).send({
      ok: true,
      node_id: result.node_id ?? null,
      reconciled_entity_count: reconciler.entities().length,
    });
  });
  app.post("/commissioning/thread", async (request, reply) => {
    void request;
    return reply.code(410).send({ ok: false, error: "thread_commissioning_out_of_scope" });
  });
  app.get("/registry", async () => ({ endpoints: await sidecar.registry() }));
  app.post<{ Params: { nodeId: string }; Body: LeaveBody }>("/nodes/:nodeId/decommission", async (request, reply) => {
    if (request.body?.confirm_node_id !== request.params.nodeId) {
      return reply.code(400).send({ ok: false, error: "node_confirmation_required" });
    }
    const { nodeId } = request.params;
    const { controller_identity_hash: hash, confirm_enrollment_id: enrollment } = request.body;
    let snapshot = await sidecar.snapshot();
    if (hash !== snapshot.controller.identity_hash || snapshot.controller.connected !== true) {
      return reply.code(409).send({ ok: false, error: "matter_controller_mismatch" });
    }
    let removed_config_count = 0;
    const pending = configs.pending(hash, nodeId);
    if (!pending) {
      const node = snapshot.nodes.find((item) => item.node_id === nodeId);
      if (!node) return reply.code(404).send({ ok: false, error: "matter_node_not_found" });
      const entries = (await sidecar.registry()).filter((item) => item.node_id === nodeId);
      if (!entries.length || entries.some((item) => item.enrollment_id !== enrollment)) {
        return reply.code(409).send({ ok: false, error: "matter_enrollment_mismatch" });
      }
      const endpoints = entries.map((item) => item.endpoint_id);
      if (projectNodes([node], hash, () => undefined).some((item) => !endpoints.includes(item.metadata.endpoint_id))
        || !await reconciler.singleOwner(hash, nodeId, endpoints)) {
        return reply.code(403).send({ ok: false, error: "matter_node_authority_unverified" });
      }
      removed_config_count = await configs.beginDeparture({
        controller_identity_hash: hash, node_id: nodeId, ...(enrollment ? { enrollment_id: enrollment } : {}),
      });
      // Never roll back authority or repeat the destructive call after an uncertain result.
      await sidecar.decommissionNode(nodeId, enrollment);
      snapshot = await sidecar.snapshot();
    }
    if (snapshot.controller.identity_hash !== hash || snapshot.controller.connected !== true
      || snapshot.nodes.some((item) => item.node_id === nodeId)) {
      return reply.code(409).send({ ok: false, error: "matter_departure_pending", physical_fabric_removal_confirmed: false });
    }
    await configs.reconcileAbsence(snapshot);
    await reconciler.fullSnapshot(snapshot);
    return { ok: true, node_id: nodeId, removed_config_count, controller_absent: true, physical_fabric_removal_confirmed: false };
  });
  app.get("/ui-config", async () => {
    const { controller } = await sidecar.snapshot();
    const schema = {
      type: "object",
      title: "Matter endpoint",
      description: "Use the node and endpoint IDs of an already commissioned Matter device.",
      required: ["controller_identity_hash", "node_id", "endpoint_id"],
      additionalProperties: false,
      properties: {
        controller_identity_hash: {
          type: "string", title: "Controller identity", readOnly: true,
          const: controller.identity_hash, default: controller.identity_hash,
        },
        node_id: { type: "string", title: "Node ID", minLength: 1 },
        endpoint_id: { type: "integer", title: "Endpoint ID", minimum: 1 },
        alias: { type: "string", title: "Display name" },
        enabled: { type: "boolean", title: "Show this endpoint in Core", default: true },
      },
    };
    return { schema };
  });
  app.get("/config", async () => ({ endpoints: configs.list(), sidecar: { configured: true, authenticated: true } }));
  app.post<{ Body: ConfigBody }>("/config", async (request, reply) => {
    const body = request.body;
    if (!validIdentity(body)
      || (body.enabled !== undefined && typeof body.enabled !== "boolean")
      || (body.alias !== undefined && typeof body.alias !== "string")) {
      return reply.code(400).send({ ok: false, error: "invalid_matter_endpoint_config" });
    }
    const { controller_identity_hash, node_id, endpoint_id } = body;
    if (configs.pending(controller_identity_hash, node_id)) {
      return reply.code(409).send({ ok: false, error: "matter_departure_pending" });
    }
    const identity = runtime();
    const { integration_id, config_id, container_id } = body;
    const saved = integration_id !== undefined || config_id !== undefined;
    if ((identity && container_id !== undefined && container_id !== identity.coreContainerId)
      || (saved && (typeof integration_id !== "string" || !uuid.test(integration_id)
        || typeof config_id !== "string" || !uuid.test(config_id) || body.id !== config_id
        || typeof container_id !== "string" || !container_id.trim()
        || (identity && integration_id !== identity.coreIntegrationId)))) {
      return reply.code(400).send({ ok: false, error: "invalid_core_binding" });
    }
    const snapshot = await sidecar.snapshot();
    const node = snapshot.nodes.find((candidate) => candidate.node_id === node_id);
    const target = node && controller_identity_hash === snapshot.controller.identity_hash
      && projectNodes([node], controller_identity_hash, () => undefined)
        .find((entity) => entity.metadata.endpoint_id === endpoint_id);
    if (!target) return reply.code(422).send({ ok: false, error: "matter_endpoint_not_found" });
    const previous = configs.get(controller_identity_hash, node_id, endpoint_id);
    // Core's validation request carries a draft id. Only saved configuration replay
    // supplies both routing UUIDs and overwrites id with the real config_id.
    if (identity && !saved) return { ok: true, validated: true, device_id: target.device_id };
    const core = saved ? { integration_id: integration_id!, config_id: config_id!, container_id: container_id! } : previous?.core;
    if (body.enabled !== false && !previous?.enabled) await sidecar.configure(node_id, endpoint_id);
    const item = await configs.set({
      controller_identity_hash, node_id, endpoint_id,
      ...(core ? { core } : {}),
      enabled: body.enabled ?? true,
      ...(body.alias ? { alias: body.alias } : {}),
    });
    try {
      await reconciler.fullSnapshot(snapshot);
    } catch (error) {
      if (previous) await configs.set(previous);
      else await configs.delete(controller_identity_hash, node_id, endpoint_id);
      throw error;
    }
    return { ...item, device_id: target.device_id };
  });
  app.post<{ Body: { config?: ConfigBody } }>("/deconfigure", async (request, reply) => {
    const config = request.body?.config;
    if (!validIdentity(config)) return reply.code(400).send({ ok: false, error: "invalid_matter_endpoint_config" });
    const { controller_identity_hash, node_id, endpoint_id } = config;
    const previous = configs.get(controller_identity_hash, node_id, endpoint_id);
    if (!previous) return { ok: true, removed: false };
    await configs.delete(controller_identity_hash, node_id, endpoint_id);
    let sidecar_config_removed = false;
    try {
      const snapshot = await sidecar.snapshot();
      await reconciler.fullSnapshot(snapshot);
      if (snapshot.controller.identity_hash === controller_identity_hash && snapshot.controller.connected === true) {
        sidecar_config_removed = await sidecar.forget(node_id, endpoint_id);
      }
    } catch { /* Local revocation stands even when sidecar cleanup is unavailable. */ }
    return { ok: true, removed: true, sidecar_config_removed, node_decommission_requested: false };
  });
  app.post<{ Body: CommandBody }>("/command", async (request, reply) => {
    const command = request.body?.command;
    if (typeof command !== "string" || !isCommand(command)) return reply.code(400).send({ ok: false, error: "unsupported_command" });
    const target = resolveTarget(request.body, reconciler);
    if (!target) return reply.code(404).send({ ok: false, error: "entity_not_found" });
    const { controller_identity_hash, node_id, endpoint_id } = target.metadata;
    if (configs.get(controller_identity_hash, node_id, endpoint_id)?.enabled !== true) {
      return reply.code(403).send({ ok: false, error: "matter_endpoint_not_configured" });
    }
    if (!target.available_commands.includes(command)) return reply.code(422).send({ ok: false, error: "command_not_negotiated" });
    if (command !== "refresh" && (options.allowMutations !== true || runtime()?.allowMutations === false)) {
      return reply.code(403).send({ ok: false, error: "matter_control_disabled" });
    }
    const idempotencyKey = String(request.headers["x-piphi-idempotency-key"] ?? "").trim();
    if (command === "refresh") {
      const result = await sidecar.command(node_id, endpoint_id, command, idempotencyKey || undefined);
      await reconciler.fullSnapshot();
      return { ok: true, entity_id: target.id, command, result };
    }
    try {
      const result = await sidecar.command(node_id, endpoint_id, command, idempotencyKey || undefined, controller_identity_hash);
      const snapshot = await sidecar.snapshot();
      await reconciler.fullSnapshot(snapshot);
      const nodes = snapshot.nodes.filter(node => node.node_id === node_id);
      const path = `${endpoint_id}/6/0`;
      const readback = result.readback as JsonObject | undefined;
      const expected = command === "turn_on";
      if (result.ok === true && result.replayed === false && result.command === command
        && result.node_id === node_id && result.endpoint_id === endpoint_id
        && readback?.controller_identity_hash === controller_identity_hash && readback.path === path
        && readback.value === expected
        && snapshot.controller.connected === true && snapshot.controller.identity_hash === controller_identity_hash
        && nodes.length === 1 && nodes[0]?.available === true && nodes[0].attributes[path] === expected
        && configs.get(controller_identity_hash, node_id, endpoint_id)?.enabled === true) {
        return { ok: true, entity_id: target.id, command, result };
      }
    } catch { /* Dispatch may have succeeded even if the response or reconciliation failed. */ }
    return reply.code(422).send({ ok: false, error: "matter_write_unconfirmed", retryable: false });
  });
  app.setErrorHandler((error, _request, reply) => {
    if (error instanceof SidecarRequestError) {
      const classified = classifySidecarError(error.status, error.code);
      return reply.code(classified.status).send({ ok: false, error: classified.code });
    }
    return reply.code(502).send({ ok: false, error: publicErrorCode(error) });
  });
  return app;
}

function classifySidecarError(status: number, code?: string): { status: 403 | 404 | 409 | 422 | 502 | 503; code: string } {
  if (status === 403 && ["matter_control_disabled", "matter_commissioning_disabled"].includes(code ?? "")) {
    return { status: 403, code: code! };
  }
  if (status === 400 || status === 422) return { status: 422, code: "matter_operation_rejected" };
  if (status === 404) return { status: 404, code: "matter_resource_not_found" };
  if (status === 409) return { status: 409, code: "matter_operation_conflict" };
  if (status === 503) return { status: 503, code: "matter_sidecar_unavailable" };
  if (status === 401 || status === 403) return { status: 502, code: "matter_sidecar_authentication_failed" };
  return { status: 502, code: "matter_sidecar_request_failed" };
}

function resolveTarget(body: CommandBody, reconciler: Reconciler) {
  if (body.entity_id === undefined && (body.node_id === undefined || body.endpoint_id === undefined)) return undefined;
  const nested = body.target === undefined ? {} : body.target;
  if (!nested || typeof nested !== "object" || Array.isArray(nested)) return undefined;
  const matches = reconciler.entities().filter(entity => {
    const { node_id, endpoint_id, controller_identity_hash } = entity.metadata;
    const aliases: JsonObject = {
      entity_id: entity.id, entityId: entity.id, device_id: entity.device_id, deviceId: entity.device_id,
      node_id, nodeId: node_id, endpoint_id, endpointId: endpoint_id,
      controller_identity_hash, controllerIdentityHash: controller_identity_hash,
    };
    return [body, nested as JsonObject].every(source =>
      Object.entries(aliases).every(([key, expected]) => source[key] === undefined || source[key] === expected));
  });
  return matches.length === 1 ? matches[0] : undefined;
}
