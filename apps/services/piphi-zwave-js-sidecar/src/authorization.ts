import { timingSafeEqual } from "node:crypto";

import type { FastifyInstance } from "fastify";

export function parentToken(): string {
  const token = process.env.PIPHI_ZWAVE_SIDECAR_TOKEN ?? "";
  const core = process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN?.trim();
  return token === core || token === "replace-with-a-long-random-token" || /[^\x21-\x7e]|,/.test(token) ? "" : token;
}

export function registerSidecarAuthorization(app: FastifyInstance): void {
  app.addHook("onRequest", async (request, reply) => {
    if (request.method === "GET" && request.routeOptions.url === "/health") return;

    const expected = parentToken();
    if (!expected) {
      return reply.code(503).send({ ok: false, reason: "sidecar_authorization_not_configured" });
    }
    // Node may discard duplicate Authorization fields from the normalized headers.
    const fields = request.raw.rawHeaders.filter((name, i) => i % 2 === 0 && name.toLowerCase() === "authorization");
    const credential = /^Bearer ([^\s,]+)$/i.exec(request.headers.authorization ?? "")?.[1];
    if (fields.length !== 1 || !credential || !constantTimeEqual(credential, expected)) {
      return reply.code(401).send({ ok: false, reason: "sidecar_authorization_failed" });
    }
  });
}

function constantTimeEqual(left: string, right: string): boolean {
  const leftBuffer = Buffer.from(left);
  const rightBuffer = Buffer.from(right);
  if (leftBuffer.length !== rightBuffer.length) return false;
  return timingSafeEqual(leftBuffer, rightBuffer);
}
