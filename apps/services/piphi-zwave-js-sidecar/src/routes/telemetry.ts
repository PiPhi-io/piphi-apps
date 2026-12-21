import type { FastifyInstance } from "fastify";

export function registerTelemetryRoutes(app: FastifyInstance): void {
  for (const path of ["/telemetry/example", "/telemetry/device/:configId/example"]) {
    app.post(path, async (_request, reply) => {
      return reply.code(410).send({ ok: false, reason: "Example telemetry is disabled" });
    });
  }
}
