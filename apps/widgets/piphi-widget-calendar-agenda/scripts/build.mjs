import { build } from "esbuild";

await build({
  entryPoints: ["src/widget.js"],
  outfile: "assets/calendar-agenda.mjs",
  platform: "browser",
  format: "esm",
  target: "es2022",
  bundle: true,
  legalComments: "none",
});
