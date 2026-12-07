import test from "node:test";
import assert from "node:assert/strict";
import { fork, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { readFile, rm, writeFile } from "node:fs/promises";
import { setTimeout as pause } from "node:timers/promises";

import { NativeStateRecoveryRequired, withNativeState, type NativeState } from "../src/native-state.js";
import { nativeFixture } from "./native-state-fixture.js";

const supported = process.platform === "win32" || process.platform === "darwin";

function worker(root: string): ChildProcess {
  const source = import.meta.url.endsWith(".ts");
  return fork(new URL(`./native-state.worker.${source ? "ts" : "js"}`, import.meta.url), [root], {
    execArgv: source ? ["--import", "tsx"] : [],
    stdio: ["ignore", "ignore", "ignore", "ipc"],
  });
}

async function message(child: ChildProcess): Promise<unknown> {
  const timeout = setTimeout(() => child.kill(), 30_000);
  try {
    return await new Promise((resolve, reject) => {
      child.once("message", resolve);
      child.once("error", reject);
      child.once("exit", () => reject(new Error("Fixture child exited before handshake")));
    });
  } finally {
    clearTimeout(timeout);
  }
}

test("native state owns one instance exclusively and releases after callback failure", { skip: !supported }, async () => {
  const first = await nativeFixture();
  const second = await nativeFixture();
  try {
    const result = await withNativeState(first.plan, async () => {
      await assert.rejects(withNativeState(first.plan, async () => 0), /Native state/);
      return withNativeState(second.plan, async () => 42);
    });
    assert.equal(result, 42);
    await assert.rejects(withNativeState(first.plan, async () => { throw new Error("synthetic-callback"); }), /synthetic-callback/);
    assert.equal(await withNativeState(first.plan, async () => "released"), "released");
    await assert.rejects(withNativeState(first.plan, async () => {
      throw new NativeStateRecoveryRequired();
    }), error => error instanceof NativeStateRecoveryRequired);
    assert.ok((await readFile(`${first.root}/.piphi-owner.lock`)).length > 0,
      "Uncertain ownership must leave the marker for manual recovery");
  } finally {
    await rm(first.root, { recursive: true, force: true });
    await rm(second.root, { recursive: true, force: true });
  }
});

test("independent processes contend and a crashed owner is never silently reclaimed", { skip: !supported }, async () => {
  const { root, plan } = await nativeFixture();
  const children: ChildProcess[] = [];
  try {
    const owner = worker(root);
    children.push(owner);
    assert.equal(await message(owner), "owned");
    const marker = await readFile(`${root}/.piphi-owner.lock`);
    const contender = worker(root);
    children.push(contender);
    assert.equal(await message(contender), "blocked");
    const exited = once(owner, "exit");
    owner.kill("SIGKILL");
    await exited;
    await assert.rejects(withNativeState(plan, async () => undefined), /Native state/);
    assert.deepEqual(await readFile(`${root}/.piphi-owner.lock`), marker);
  } finally {
    for (const child of children) {
      if (child.exitCode === null && child.signalCode === null) {
        const exited = once(child, "exit");
        child.kill("SIGKILL");
        await exited;
      }
    }
    await rm(root, { recursive: true, force: true });
  }
});

test("changed ownership metadata is preserved rather than deleted or taken over", { skip: !supported }, async () => {
  const { root, plan } = await nativeFixture();
  try {
    await assert.rejects(withNativeState(plan, async () => {
      await writeFile(`${root}/.piphi-owner.lock`, "synthetic-changed-marker");
    }), /Native state/);
    assert.equal(await readFile(`${root}/.piphi-owner.lock`, "utf8"), "synthetic-changed-marker");
    await assert.rejects(withNativeState(plan, async () => undefined), /Native state/);
    assert.equal(await readFile(`${root}/.piphi-owner.lock`, "utf8"), "synthetic-changed-marker");
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("private native writes preserve collisions, replace complete bytes and expire capabilities", { skip: !supported }, async () => {
  const { root, plan } = await nativeFixture();
  let retained: NativeState | undefined;
  try {
    await withNativeState(plan, async state => {
      retained = state;
      await state.createPrivate("config/fixture.bin", Buffer.from([0, 255, 10, 13]));
      assert.deepEqual(await readFile(`${plan.configDir}/fixture.bin`), Buffer.from([0, 255, 10, 13]));
      await assert.rejects(state.createPrivate("config/fixture.bin", Buffer.from("collision")), /Native state/);
      assert.deepEqual(await readFile(`${plan.configDir}/fixture.bin`), Buffer.from([0, 255, 10, 13]));
      let observing = true;
      let observationError: unknown;
      let reads = 0;
      const observer = (async () => {
        while (observing) {
          const value = await readFile(`${plan.configDir}/fixture.bin`);
          assert.ok(value.equals(Buffer.from([0, 255, 10, 13])) || value.equals(Buffer.from("new-complete-file")));
          reads++;
          await pause(25);
        }
      })().catch(error => { observationError = error; });
      try {
        await state.replacePrivate("config/fixture.bin", Buffer.from("new-complete-file"));
      } finally {
        observing = false;
        await observer;
      }
      assert.equal(observationError, undefined, "A reader must see a complete old or new file, never partial bytes");
      assert.ok(reads > 0);
      assert.equal(await readFile(`${plan.configDir}/fixture.bin`, "utf8"), "new-complete-file");
      await state.replacePrivate("data/first.bin", Buffer.from("first"));
      for (const path of ["../outside", "/absolute", "secrets/password", ".piphi-owner.lock", "config/../secrets/password", "config/missing/file"]) {
        await assert.rejects(state.createPrivate(path, Buffer.from("must-not-appear")), /Native state/);
      }
      await assert.rejects(state.createPrivate("data/oversize", Buffer.alloc(1_048_577)), /Native state/);
    });
    await assert.rejects(retained!.createPrivate("config/expired", Buffer.from("expired")), /Native state/);
    assert.equal(await withNativeState(plan, async () => true), true);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
