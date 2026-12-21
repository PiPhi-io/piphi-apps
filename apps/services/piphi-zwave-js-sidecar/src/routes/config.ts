import type { FastifyInstance } from "fastify";
import {
  buildConfigApplyResponse,
  buildConfigRemoveResponse,
  type RuntimeConfigSnapshot,
} from "piphi-runtime-kit-node";

import { applyConfig, configSync, registry, removeConfig } from "../state.js";
import type { DeviceConfig } from "../types.js";

export function registerConfigRoutes(app: FastifyInstance): void {
  app.post("/config", async (request, reply) => {
    const payload = request.body as DeviceConfig;
    try {
      await applyConfig(payload);
    } catch (error) {
      const reason = error instanceof Error && /^[a-z0-9_ ]{1,80}$/i.test(error.message) ? error.message : "configuration_failed";
      const validationFailure = /^(id |controller_path |event_queue_capacity |command_queue_capacity )/.test(reason);
      const status = reason === "only_one_controller_configuration_is_supported" || reason === "controller_administration_busy"
        ? 409
        : validationFailure ? 400 : 503;
      return reply.code(status).send({ ok: false, reason });
    }
    return buildConfigApplyResponse({
      configId: payload.configId ?? payload.id,
      containerId: payload.containerId,
      metadata: {
        controller_path_configured: true,
        alias: payload.alias ?? null,
      },
    });
  });

  app.post("/config/sync", async (request) => {
    const snapshot = request.body as RuntimeConfigSnapshot<DeviceConfig>;
    return configSync.applySnapshot(snapshot, {
      activeConfigIds: registry.ids(),
      applyConfig,
      removeConfig,
      getActiveConfigIds: () => registry.ids(),
    });
  });

  app.post("/deconfigure", async (request, reply) => {
    const payload = (request.body ?? {}) as { config_id?: string; configId?: string };
    if ((payload.config_id !== undefined && typeof payload.config_id !== "string") ||
        (payload.configId !== undefined && typeof payload.configId !== "string") ||
        (payload.config_id !== undefined && payload.configId !== undefined && payload.config_id !== payload.configId)) {
      return reply.code(400).send({ ok: false, reason: "invalid_or_conflicting_id" });
    }
    const configId = payload.config_id ?? payload.configId;
    if (!configId) {
      return { ok: false, reason: "missing config_id" };
    }
    const removed = await removeConfig(configId);
    return buildConfigRemoveResponse({
      configId,
      removed,
    });
  });

  app.post("/deconfigure/:configId", async (request) => {
    const { configId } = request.params as { configId: string };
    const removed = await removeConfig(configId);
    return buildConfigRemoveResponse({
      configId,
      removed,
    });
  });
}
