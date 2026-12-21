import type { FastifyInstance } from "fastify";
import { buildEventListResponse } from "piphi-runtime-kit-node";

import { readZWaveEvents, registry, zwaveNetworkSnapshot } from "../state.js";

export function registerEventRoutes(app: FastifyInstance): void {
  app.get("/events", async () => {
    return buildEventListResponse(registry.recentEvents);
  });

  app.get("/v1/zwave/events", async (request, reply) => {
    const query = request.query as { after?: string; limit?: string };
    const after = query.after == null ? 0 : Number(query.after);
    const limit = query.limit == null ? 100 : Number(query.limit);
    if (!Number.isInteger(after) || after < 0 || !Number.isInteger(limit) || limit < 1 || limit > 500) {
      return reply.code(400).send({ ok: false, reason: "after and limit must be bounded integers" });
    }
    return readZWaveEvents(after, limit);
  });

  app.get("/v1/zwave/snapshot", async (_request, reply) => {
    try {
      return zwaveNetworkSnapshot();
    } catch (error) {
      return reply.code(503).send({
        ok: false,
        reason: error instanceof Error ? error.message : "snapshot_unavailable",
      });
    }
  });

  for (const path of ["/events/example", "/events/device/:configId/example"]) {
    app.post(path, async (_request, reply) => {
      return reply.code(410).send({ ok: false, reason: "Example events are disabled" });
    });
  }
}
