import { readFile } from "node:fs/promises";
import { build } from "esbuild";
import manifest from "../widget.manifest.json" with { type: "json" };

const check = process.argv.includes("--check");
const result = await build({
  entryPoints: ["src/widget.js"],
  outfile: manifest.entry,
  write: !check,
  platform: "browser",
  format: "esm",
  target: "es2022",
  bundle: true,
});
if (check && !(await readFile(manifest.entry)).equals(result.outputFiles[0].contents)) {
  throw new Error(`${manifest.entry} is stale; run npm run build and update manifest integrity`);
}
