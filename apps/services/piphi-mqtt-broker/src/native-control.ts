import type { Readable } from "node:stream";
import { chiefStartSchema } from "./native-chief-contract.js";

export function bindNativeChiefControl(input: Readable, stop: AbortController): {
  started: Promise<boolean>; failed(): boolean; dispose(): void;
} {
  let accepted = false;
  let bad = false;
  let bytes = 0;
  let pending = Buffer.alloc(0);
  let resolveStart: (value: boolean) => void;
  const started = new Promise<boolean>(resolve => { resolveStart = resolve; });
  const cancel = () => { resolveStart(false); };
  const fail = () => { bad = true; stop.abort(); resolveStart(false); };
  const ended = () => { stop.abort(); resolveStart(false); };
  const timer = setTimeout(fail, 10_000);
  timer.unref();
  const data = (chunk: Buffer | string) => {
    const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    bytes += buffer.length;
    if (bytes > 4096) { fail(); return; }
    if (accepted) { if (buffer.toString("utf8").trim()) fail(); return; }
    pending = Buffer.concat([pending, buffer]);
    const newline = pending.indexOf(10);
    if (newline < 0) return;
    try {
      const message: unknown = JSON.parse(pending.subarray(0, newline).toString("utf8"));
      if (!message || typeof message !== "object" || Array.isArray(message)) throw new Error();
      const record = message as Record<string, unknown>;
      const keys = Object.keys(record).sort();
      if (keys.join(",") !== [...chiefStartSchema.required].sort().join(",")
        || record.contract !== chiefStartSchema.properties.contract.const
        || record.command !== chiefStartSchema.properties.command.const
        || pending.subarray(newline + 1).toString("utf8").trim()) throw new Error();
      accepted = true;
      pending = Buffer.alloc(0);
      clearTimeout(timer);
      resolveStart(!stop.signal.aborted);
    } catch { fail(); }
  };
  stop.signal.addEventListener("abort", cancel);
  input.on("data", data);
  input.on("end", ended);
  input.on("error", fail);
  input.resume();
  if (stop.signal.aborted) resolveStart!(false);
  return {
    started, failed: () => bad,
    dispose: () => {
      clearTimeout(timer);
      stop.signal.removeEventListener("abort", cancel);
      input.off("data", data);
      input.off("end", ended);
      input.off("error", fail);
      input.pause();
      resolveStart(false);
    },
  };
}
