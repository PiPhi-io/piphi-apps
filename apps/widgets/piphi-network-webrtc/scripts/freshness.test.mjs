import test from "node:test";
import assert from "node:assert/strict";
import { cp, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { createRequire } from "node:module";

test("installed checks reject CRLF-only drift in each generated file", async t => {
  const dir = await mkdtemp(join(tmpdir(), "webrtc-check-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  for (const name of ["scripts/build-installed.mjs", "widgets/webrtc-camera/src", "widgets/webrtc-camera/widget.manifest.json"]) {
    await cp(new URL(`../${name}`, import.meta.url), join(dir, name), { recursive: true });
  }
  const require = createRequire(new URL("../widgets/webrtc-camera/package.json", import.meta.url));
  const run = (...args) => spawnSync(process.execPath, ["scripts/build-installed.mjs", ...args], {
    cwd: dir, encoding: "utf8",
    env: { ...process.env, NODE_PATH: join(require.resolve("esbuild/package.json"), "../..") },
  });
  const build = run();
  assert.equal(build.status, 0, build.stderr);
  assert.equal(run("--check").status, 0);
  for (const name of ["assets/webrtc-camera.mjs", "package.source.json"]) {
    const file = join(dir, name);
    const bytes = await readFile(file);
    await writeFile(file, bytes.toString().replaceAll("\n", "\r\n"));
    const check = run("--check");
    assert.notEqual(check.status, 0, name);
    assert.ok(check.stderr.includes(`Stale installed file: ${name}`));
    await writeFile(file, bytes);
  }
});
