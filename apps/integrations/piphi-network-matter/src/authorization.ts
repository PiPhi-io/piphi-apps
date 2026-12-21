import { timingSafeEqual } from "node:crypto";
import type { FastifyInstance } from "fastify";
import { settingsFromEnv, type Settings } from "./settings.js";

export function registerCoreAuthorization(app: FastifyInstance, allowUnauthenticatedForTests = false) {
  if (allowUnauthenticatedForTests === true && process.env.NODE_ENV === "test"
    && !process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN && !process.env.PIPHI_MATTER_SIDECAR_TOKEN) return () => undefined;
  let runtime: Settings | undefined;
  app.addHook("onReady", async () => { runtime = settingsFromEnv(); });
  app.addHook("onRequest", async (request, reply) => {
    const path = request.url.split("?", 1)[0] ?? request.url;
    if (path === "/health") return;
    const names = request.raw.rawHeaders.filter((_, i) => i % 2 === 0).map(name => name.toLowerCase());
    const credential = request.headers["x-piphi-integration-token"];
    if (!runtime || names.includes("authorization")
      || names.filter(name => name === "x-container-id").length !== 1
      || names.filter(name => name === "x-piphi-integration-token").length !== 1
      || request.headers["x-container-id"] !== runtime.coreContainerId
      || typeof credential !== "string" || !constantTimeEqual(credential, runtime.coreToken)) {
      return reply.code(401).send({ ok: false, error: "core_authorization_failed" });
    }
  });
  return () => runtime;
}

function constantTimeEqual(left: string, right: string): boolean {
  const leftBuffer = Buffer.from(left);
  const rightBuffer = Buffer.from(right);
  return leftBuffer.length === rightBuffer.length && timingSafeEqual(leftBuffer, rightBuffer);
}
