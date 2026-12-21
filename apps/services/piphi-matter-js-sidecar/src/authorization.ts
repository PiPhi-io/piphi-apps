import { timingSafeEqual } from "node:crypto";

import type { FastifyInstance } from "fastify";

const PUBLIC_PATHS = new Set(["/health"]);

export function registerSidecarAuthorization(app: FastifyInstance, allowUnauthenticatedForTests = false): void {
  if (allowUnauthenticatedForTests === true && process.env.NODE_ENV === "test"
    && !process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN && !process.env.PIPHI_MATTER_SIDECAR_TOKEN) return;
  const expected = process.env.PIPHI_MATTER_SIDECAR_TOKEN;
  const internal = process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN?.trim();
  app.addHook("onReady", async () => {
    if (!expected || !/^[A-Za-z0-9._~+/-]+=*$/.test(expected) || expected === internal) {
      throw new Error("A distinct PIPHI_MATTER_SIDECAR_TOKEN is required");
    }
  });
  app.addHook("onRequest", async (request, reply) => {
    const path = request.url.split("?", 1)[0] ?? request.url;
    if (PUBLIC_PATHS.has(path)) return;

    // Node's normalized headers can discard duplicate Authorization lines.
    const names = request.raw.rawHeaders.filter((_, i) => i % 2 === 0).map(name => name.toLowerCase());
    const credential = /^Bearer ([A-Za-z0-9._~+/-]+=*)$/i.exec(request.headers.authorization ?? "")?.[1];
    if (!expected || !credential || names.filter(name => name === "authorization").length !== 1
      || names.includes("x-piphi-integration-token") || !constantTimeEqual(credential, expected)) {
      return reply.code(401).send({ ok: false, error: "sidecar_authorization_failed" });
    }
  });
}

function constantTimeEqual(left: string, right: string): boolean {
  const leftBuffer = Buffer.from(left);
  const rightBuffer = Buffer.from(right);
  if (leftBuffer.length !== rightBuffer.length) return false;
  return timingSafeEqual(leftBuffer, rightBuffer);
}
