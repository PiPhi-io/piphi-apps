import { createHash } from "node:crypto";
import { mkdir, open, readFile } from "node:fs/promises";
import { join } from "node:path";

import { requireStateDirectory } from "./settings.js";
const digest = (value: string) => createHash("sha256").update(value).digest("hex");
type Outcome = "confirmed" | "rejected" | "unknown" | "conflict";

export function writeResult(outcome: Outcome, replayed = false) {
  return {
    ok: outcome === "confirmed", outcome, replayed, retryable: false,
    ...(outcome === "confirmed" ? {} : {
      error: outcome === "conflict" ? "idempotency_key_conflict" : `set_value_${outcome}`,
    }),
  };
}

// Only digests and terminal status are retained. An incomplete reservation
// (including process death after radio dispatch) never authorizes a resend.
export async function writeOnce(key: string, intent: unknown, dispatch: () => Promise<void>) {
  const directory = join(requireStateDirectory(), "write-intents");
  const hash = digest(JSON.stringify(intent));
  const path = join(directory, digest(key));
  await mkdir(directory, { recursive: true, mode: 0o700 });
  let file;
  try {
    file = await open(path, "wx", 0o600);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    const record = await readFile(path, "utf8");
    if (record.length < hash.length) return writeResult("unknown", true);
    if (!record.startsWith(hash)) return writeResult("conflict");
    const status = record.slice(hash.length);
    return writeResult(status === "confirmed" || status === "rejected" ? status : "unknown", true);
  }
  try {
    await file.writeFile(hash);
    await file.sync();
    if (process.platform !== "win32") {
      const parent = await open(directory, "r");
      try { await parent.sync(); } finally { await parent.close(); }
    }
    let status: Outcome = "confirmed";
    try {
      await dispatch();
    } catch (error) {
      const reason = error instanceof Error ? error.message : "";
      if (!/^(?:set_value_rejected_(?:no_device_support|fail|endpoint_not_found|not_implemented|invalid_value)|unknown_value_id|value_.*)$/.test(reason)) {
        return writeResult("unknown");
      }
      status = "rejected";
    }
    await file.writeFile(status);
    await file.sync();
    return writeResult(status);
  } finally {
    await file.close();
  }
}
