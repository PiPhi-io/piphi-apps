import { lstat, readFile } from "node:fs/promises";
import { posix, win32 } from "node:path";
import { nativeAbsolutePath, type NativePlatform } from "./native-config.js";

export async function resolveNativeBundle(
  root: string, platform: NativePlatform, arch: string,
): Promise<{ executable: string; sha256: string }> {
  try {
    const base = nativeAbsolutePath(root, platform);
    const path = platform === "win32" ? win32 : posix;
    const metadataPath = path.join(base, "bundle-manifest.json");
    const info = await lstat(metadataPath);
    if (!info.isFile() || info.isSymbolicLink() || info.nlink !== 1 || info.size > 8_388_608) throw new Error();
    const manifest = JSON.parse(await readFile(metadataPath, "utf8")) as Record<string, unknown>;
    if (!manifest || manifest.schema_version !== 1 || manifest.package !== "piphi-mqtt-broker"
      || manifest.platform !== (platform === "win32" ? "windows" : "macos")
      || manifest.arch !== arch || !Array.isArray(manifest.files)) throw new Error();
    const name = `bin/mosquitto${platform === "win32" ? ".exe" : ""}`;
    const entries = manifest.files.filter((entry: unknown) =>
      entry && typeof entry === "object" && (entry as Record<string, unknown>).path === name);
    if (entries.length !== 1 || typeof entries[0].sha256 !== "string" || !/^[a-f0-9]{64}$/.test(entries[0].sha256)) throw new Error();
    return { executable: path.join(base, ...name.split("/")), sha256: entries[0].sha256 };
  } catch {
    throw new Error("Native bundle metadata is invalid");
  }
}
