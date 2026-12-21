import { createRequire } from "node:module";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import legacy from "../widgets/webrtc-camera/widget.manifest.json" with { type: "json" };

const root = fileURLToPath(new URL("../", import.meta.url));
const require = createRequire(new URL("../widgets/webrtc-camera/package.json", import.meta.url));
const { name, description, version, settings_schema_version, translations } = legacy;
const entry = "assets/webrtc-camera.mjs";
const source = {
  schema_version: "1",
  identity: { publisher_id: "io.piphi", package_id: "webrtc.camera", version },
  name, description, origin: "standalone", sdk_version_range: ">=0.6.1,<0.7",
  widgets: [{
    id: "webrtc-camera", name, description, runtime: "sandboxed_bundle", entry,
    permissions: legacy.security.permissions,
    binding_slots: [{
      id: "camera", label: "Camera", required: true,
      binding_modes: legacy.binding_modes, value_kinds: legacy.value_kinds,
      capability_requirements: legacy.capability_requirements,
    }],
    // Core's saved binding is the only source of camera identity.
    settings: legacy.settings.filter(({ id }) => id !== "camera"),
    settings_schema_version, translations, default_column_span: 6, default_row_span: 4,
  }],
};
const result = await require("esbuild").build({
  absWorkingDir: root, entryPoints: ["widgets/webrtc-camera/src/widget.js"],
  bundle: true, platform: "browser", format: "esm", target: "es2022",
  legalComments: "none", write: false,
});
const check = process.argv.includes("--check");
if (!check) await mkdir(new URL("../assets/", import.meta.url), { recursive: true });
for (const [name, content] of [
  ["package.source.json", JSON.stringify(source, null, 2) + "\n"],
  [entry, result.outputFiles[0].text],
]) {
  const path = new URL(`../${name}`, import.meta.url);
  if (!check) await writeFile(path, content);
  else if (!(await readFile(path)).equals(Buffer.from(content))) {
    throw new Error(`Stale installed file: ${name}`);
  }
}
