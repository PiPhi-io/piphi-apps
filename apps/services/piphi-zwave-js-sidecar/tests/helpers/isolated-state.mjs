import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const dir = mkdtempSync(join(tmpdir(), "piphi-zwave-test-"));
process.env.PIPHI_ZWAVE_STATE_DIR = dir;
delete process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN;
delete process.env.PIPHI_CONTAINER_ID;
delete process.env.PIPHI_ZWAVE_SIDECAR_TOKEN;
process.on("exit", () => rmSync(dir, { recursive: true, force: true }));
