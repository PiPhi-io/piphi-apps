import assert from "node:assert/strict";
import test from "node:test";
import { nativeLaunchMode } from "../src/native-mode.js";

test("managed workers require owned control and an admitted portable bundle", () => {
  assert.equal(nativeLaunchMode(["--managed", "--chief-control", "--bundle-root", "bundle"], "win32"), "managed");
  for (const args of [
    ["--managed", "--bundle-root", "bundle"],
    ["--managed", "--chief-control", "--binary", "broker.exe", "--sha256", "hash"],
    ["--managed", "--development", "--chief-control", "--bundle-root", "bundle"],
    [],
  ]) assert.throws(() => nativeLaunchMode(args, "win32"));
});

test("manual development remains explicit and unsupported platforms stay rejected", () => {
  assert.equal(nativeLaunchMode(["--development"], "win32"), "development");
  assert.throws(() => nativeLaunchMode(["--development"], "linux"));
});
