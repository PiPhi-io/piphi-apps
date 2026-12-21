import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import source from "../package.source.json" with { type: "json" };
import manifest from "../widget.manifest.json" with { type: "json" };
import pkg from "../package.json" with { type: "json" };
import lock from "../package-lock.json" with { type: "json" };

test("offline archive and simulator use the same standalone entry, integrity and theme", () => {
  const [widget] = source.widgets;
  assert.equal(widget.entry, "assets/zigbee2mqtt-network-map.mjs");
  assert.equal(manifest.entry, `./${widget.entry}`);
  assert.deepEqual(manifest.styles, [`./${widget.themes[0].stylesheet}`]);
  assert.ok(readFileSync(widget.themes[0].stylesheet).length);
  const hash = createHash("sha256").update(readFileSync(widget.entry)).digest("base64");
  assert.equal(manifest.integrity, `sha256-${hash}`);
});

test("only the exercised SDK and protocol are declared", () => {
  const sdk = "piphi-network-widget-sdk";
  assert.equal(pkg.dependencies[sdk], "0.6.1");
  assert.equal(lock.packages[`node_modules/${sdk}`].version, "0.6.1");
  assert.deepEqual(manifest.sdk_compatibility, { minimum: "0.6.1", maximum: "0.6.1" });
  assert.equal(source.sdk_version_range, "==0.6.1");
  for (const contract of [source, manifest]) {
    assert.equal(contract.marketplace.compatibility[0].widget_sdk, source.sdk_version_range);
    assert.equal(contract.marketplace.compatibility[0].host_protocol, "piphi.widget.host/1");
  }
});
