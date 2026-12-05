import type { NativeGeneration, NativeIdentityTransaction } from "./native-generation.js";
import { withNativeIdentityTransaction } from "./native-generation.js";
import { loadNativeHealthCredentials } from "./native-identity.js";
import type { NativeBrokerPlan } from "./native-config.js";
import { NativeStateRecoveryRequired } from "./native-state.js";

export interface NativeBrokerExit { code: number | null; signal: NodeJS.Signals | null }
export interface NativeBrokerProcess {
  pid: number;
  exited: Promise<NativeBrokerExit>;
  stop(): Promise<boolean>;
}
export interface NativeHealthCredentials { username: string; password: Buffer; topic: string }
export interface NativeBrokerRuntime {
  start(generation: NativeGeneration): Promise<NativeBrokerProcess>;
  probe(generation: NativeGeneration, credentials: NativeHealthCredentials, signal: AbortSignal): Promise<void>;
}
export interface NativeWorkerOptions {
  signal: AbortSignal;
  startupTimeoutMs?: number;
  onReady?: (generation: NativeGeneration, pid: number) => void;
}
export async function superviseNativeBroker(
  tx: NativeIdentityTransaction, runtime: NativeBrokerRuntime,
  credentials: NativeHealthCredentials, options: NativeWorkerOptions,
): Promise<void> {
  const failure = () => new Error("Native worker failed");
  const timeout = options.startupTimeoutMs ?? 10_000;
  if (!Number.isSafeInteger(timeout) || timeout < 100 || timeout > 60_000) throw failure();
  let child: NativeBrokerProcess | undefined;
  let stopTask: Promise<boolean> | undefined;
  let committed = false;
  const waitForStop = () => {
    let handler: () => void;
    const promise = new Promise<void>(resolve => {
      handler = resolve;
      if (options.signal.aborted) resolve();
      else options.signal.addEventListener("abort", handler, { once: true });
    });
    return { promise, dispose: () => options.signal.removeEventListener("abort", handler!) };
  };
  const stopOwned = async (): Promise<boolean> => {
    if (!child) return true;
    stopTask ??= child.stop().catch(async error => {
      if (error instanceof NativeStateRecoveryRequired) throw error;
      // If OS cleanup fails, retain the enclosing instance lease until exit is
      // actually observed. Never roll back/release beneath an unknown process.
      await child!.exited;
      return false;
    });
    const clean = await stopTask;
    await child.exited;
    return clean;
  };
  const cancellation = waitForStop();
  try {
    if (options.signal.aborted) throw failure();
    const generation = await tx.prepare();
    if (options.signal.aborted) throw failure();
    await tx.activate(generation.id);
    child = await runtime.start(generation);
    let exit: NativeBrokerExit | undefined;
    const unexpectedExit = child.exited.then(result => { exit = result; throw failure(); });
    unexpectedExit.catch(() => {});
    const deadline = new AbortController();
    const startupSignal = AbortSignal.any([options.signal, deadline.signal]);
    const timer = setTimeout(() => deadline.abort(), timeout);
    let abortHandler: () => void;
    const aborted = new Promise<never>((_, reject) => {
      abortHandler = () => reject(failure());
      if (startupSignal.aborted) abortHandler();
      else startupSignal.addEventListener("abort", abortHandler, { once: true });
    });
    try {
      await Promise.race([runtime.probe(generation, credentials, startupSignal), unexpectedExit, aborted]);
    } finally {
      clearTimeout(timer);
      startupSignal.removeEventListener("abort", abortHandler!);
      deadline.abort();
    }
    if (exit || options.signal.aborted) throw failure();
    await tx.commit();
    committed = true;
    if (exit) throw failure();
    options.onReady?.(generation, child.pid);
    await Promise.race([cancellation.promise, unexpectedExit]);
    if (!await stopOwned()) throw failure();
  } catch (error) {
    await stopOwned();
    if (error instanceof NativeStateRecoveryRequired) throw error;
    if (!committed) await tx.rollback();
    throw failure();
  } finally {
    cancellation.dispose();
  }
}

/** Holds the transaction/instance owner for the entire broker lifetime. */
export async function runNativeWorker(plan: NativeBrokerPlan, runtime: NativeBrokerRuntime, options: NativeWorkerOptions): Promise<void> {
  await withNativeIdentityTransaction(plan, async tx => {
    const credentials = await loadNativeHealthCredentials(plan);
    try {
      await superviseNativeBroker(tx, runtime, credentials, options);
    } finally {
      credentials.password.fill(0);
    }
  });
}
