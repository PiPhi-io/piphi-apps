import express, { type Request, type Response } from "express";
import {
  buildConfigApplyResponse,
  ConfigSyncCoordinator,
  type RuntimeConfig,
  type RuntimeConfigSnapshot,
} from "piphi-runtime-kit-node";
import {
  formatExpressRuntimeAuthSyncLog,
  syncRuntimeAuthFromExpressRequest,
} from "piphi-runtime-kit-node/adapters/express";

import { configureGPSDevice, deconfigureGPSDevice, gpsIdentity, InvalidRemovalTarget } from "../../lib/gps.js";
import { getActiveConfigs, getRuntimeContext } from "../../lib/runtime.js";
import { logger } from "../../server.js";

export const router = express.Router();
const configSync = new ConfigSyncCoordinator(getRuntimeContext().processState);

interface GPSRuntimeConfig extends RuntimeConfig, Record<string, unknown> {
  path: string;
  config_id?: string;
  container_id?: string | null;
  integration_id?: string | null;
}

function syncRuntimeAuthFromRequest(req: Request, payload: Record<string, unknown>): void {
  const runtime = getRuntimeContext();
  syncRuntimeAuthFromExpressRequest(
    runtime,
    req,
    typeof payload.container_id === "string" ? payload.container_id : null,
  );
  logger.info(
    formatExpressRuntimeAuthSyncLog(
      req,
      typeof payload.container_id === "string" ? payload.container_id : null,
    ),
  );
}

router.post("/config", async (req: Request, res: Response) => {
  const payload = (req.body ?? {}) as Record<string, unknown>;
  syncRuntimeAuthFromRequest(req, payload);

  logger.info(
    `gps_config_apply config_id=${String(payload.id ?? "gps-device")} managed=${typeof payload.container_id === "string"}`,
  );

  const result = await configureGPSDevice(payload);
  return res.json({
    ...buildConfigApplyResponse({
      configId: String(result.device_id ?? payload.id ?? payload.path ?? "gps-device"),
      containerId: typeof payload.container_id === "string" ? payload.container_id : null,
      metadata: {
        path: result.path,
        device: result.device ?? null,
        message: result.message,
      },
    }),
    path: result.path,
    message: result.message,
    device: result.device ?? null,
  });
});

router.post("/config/sync", async (req: Request, res: Response) => {
  const payload = (req.body ?? {}) as Record<string, unknown>;
  syncRuntimeAuthFromRequest(req, payload);

  const snapshot = payload as unknown as RuntimeConfigSnapshot<GPSRuntimeConfig>;
  if (!Array.isArray(snapshot.configs)) {
    return res.status(400).json({
      ok: false,
      error: "configs must be an array",
    });
  }

  // The coordinator reconciles by id, including when Core only supplied config_id.
  const ids = new Set<string>();
  const paths = new Set<string>();
  snapshot.configs = snapshot.configs.map((config) => {
    const { configId } = gpsIdentity(config);
    if (ids.has(configId) || paths.has(config.path)) throw new InvalidRemovalTarget();
    ids.add(configId);
    paths.add(config.path);
    return { ...config, id: configId };
  });
  const activeConfigIds = getActiveConfigs().map((config) => config.configId);
  const result = await configSync.applySnapshot(snapshot, {
    activeConfigIds,
    applyConfig: async (config) => {
      await configureGPSDevice({
        ...config,
        config_id: config.config_id ?? config.configId ?? config.id,
        container_id: config.container_id ?? config.containerId ?? null,
        integration_id: config.integration_id ?? config.integrationId ?? null,
      });
    },
    removeConfig: async (configId) => {
      const active = getActiveConfigs().find((config) => config.configId === configId);
      if (!active) {
        return false;
      }
      const removed = await deconfigureGPSDevice({
        config_id: configId,
        ...(active.path ? { path: active.path } : {}),
      });
      return removed.removed > 0;
    },
    getActiveConfigIds: () => getActiveConfigs().map((config) => config.configId),
  });

  return res.json(result);
});

router.use((error: unknown, _req: Request, res: Response, next: express.NextFunction) => {
  if (!(error instanceof InvalidRemovalTarget)) return next(error);
  res.status(400).json({ ok: false, error: "Invalid GPS configuration identity" });
});
