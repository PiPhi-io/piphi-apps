/** Managed activation uses the same worker, but never the manual binary path. */
export function nativeLaunchMode(args: readonly string[], platform: string): "managed" | "development" {
  if (!["win32", "darwin"].includes(platform)) throw new Error("Unsupported native platform");
  const managed = args.includes("--managed");
  const development = args.includes("--development");
  if (managed === development) throw new Error("Choose exactly one native launch mode");
  if (managed && (!args.includes("--chief-control") || !args.includes("--bundle-root")
    || args.includes("--binary") || args.includes("--sha256"))) {
    throw new Error("Managed workers require Chief-owned control and a portable bundle");
  }
  return managed ? "managed" : "development";
}
