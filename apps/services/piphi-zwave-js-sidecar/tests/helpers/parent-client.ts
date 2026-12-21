import type { TestContext } from "node:test";
import type { InjectOptions } from "fastify";
import { createApp } from "../../src/app.js";

export function createParentClient(t: TestContext) {
  const previous = process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
  const token = "synthetic-parent-token";
  process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = token;
  const app = createApp();
  t.after(async () => {
    await app.close();
    if (previous === undefined) delete process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
    else process.env.PIPHI_ZWAVE_SIDECAR_TOKEN = previous;
  });
  return {
    inject(options: InjectOptions) {
      return app.inject({ ...options, headers: { ...options.headers, authorization: `Bearer ${token}` } });
    },
  };
}
