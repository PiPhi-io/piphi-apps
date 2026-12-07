import assert from "node:assert/strict";
import { PassThrough } from "node:stream";
import test from "node:test";

import { bindNativeChiefControl } from "../src/native-control.js";
import { chiefContractFixtures } from "./native-chief-contract.fixture.js";

test("Chief control requires a valid start and EOF requests cleanup", async () => {
  const input = new PassThrough();
  const stop = new AbortController();
  const control = bindNativeChiefControl(input, stop);
  try {
    input.write(JSON.stringify(chiefContractFixtures.start.valid[0]) + "\n");
    assert.equal(await control.started, true);
    assert.equal(stop.signal.aborted, false);
    input.end();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(stop.signal.aborted, true);
    assert.equal(control.failed(), false);
  } finally { control.dispose(); }
});

test("EOF before start cannot launch a broker", async () => {
  const input = new PassThrough();
  const stop = new AbortController();
  const control = bindNativeChiefControl(input, stop);
  try {
    input.end();
    assert.equal(await control.started, false);
    assert.equal(stop.signal.aborted, true);
  } finally { control.dispose(); }
});

for (const message of [
  ...chiefContractFixtures.start.invalid.map(value => JSON.stringify(value) + "\n"),
  '{"contract":"wrong","command":"start"}\n',
  '{"contract":"piphi.mqtt-worker-control.v1","command":"start","args":["unexpected"]}\n',
  "not-json\n", "x".repeat(4097),
]) {
  test("malformed or oversized Chief control never starts", async () => {
    const input = new PassThrough();
    const stop = new AbortController();
    const control = bindNativeChiefControl(input, stop);
    try {
      input.write(message);
      assert.equal(await control.started, false);
      assert.equal(control.failed(), true);
      assert.equal(stop.signal.aborted, true);
    } finally { control.dispose(); }
  });
}
