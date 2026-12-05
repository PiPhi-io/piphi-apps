import assert from "node:assert/strict";
import { mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { resolveNativeBundle } from "../src/native-bundle.js";

const supported = process.platform === "win32" || process.platform === "darwin";

test("portable bundle resolves its pinned broker without a caller PATH lookup", { skip: !supported }, async () => {
  const root = await realpath(await mkdtemp(join(tmpdir(), "piphi-native-bundle-")));
  try {
    const suffix = process.platform === "win32" ? ".exe" : "";
    const manifest = {
      schema_version: 1, package: "piphi-mqtt-broker",
      platform: process.platform === "win32" ? "windows" : "macos", arch: process.arch,
      files: [{ path: `bin/mosquitto${suffix}`, sha256: "a".repeat(64) }],
    };
    await writeFile(join(root, "bundle-manifest.json"), JSON.stringify(manifest));
    assert.deepEqual(await resolveNativeBundle(root, process.platform as "win32" | "darwin", process.arch), {
      executable: join(root, "bin", `mosquitto${suffix}`), sha256: "a".repeat(64),
    });
    manifest.arch = "wrong-architecture" as typeof process.arch;
    await writeFile(join(root, "bundle-manifest.json"), JSON.stringify(manifest));
    await assert.rejects(resolveNativeBundle(root, process.platform as "win32" | "darwin", process.arch), /Native bundle/);
  } finally { await rm(root, { recursive: true, force: true }); }
});
