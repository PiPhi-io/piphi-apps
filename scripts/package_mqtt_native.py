"""Assemble an inert, hash-locked Mosquitto native candidate bundle.

No downloads, executable launches, installers, service registration or secret
generation. Inputs are reviewed files in a private staging directory. Structural
validation is NOT signature, dependency-closure or runtime qualification.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import stat
import struct
from urllib.parse import urlsplit
from pathlib import Path, PurePosixPath
import zipfile

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_FILES = 20_000
TARGETS = {("windows", "x64"), ("windows", "arm64"), ("macos", "x64"), ("macos", "arm64")}
APP_MODULES = (
    "cli", "config", "identity", "mosquitto", "healthcheck", "diagnostics",
    "native-config", "native-permissions", "native-state", "native-identity", "native-generation",
    "native-worker", "native-runtime", "native-cli",
    "native-guard-client", "native-guardian", "native-process",
    "native-bundle",
    "native-control", "native-chief-contract",
)
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def require(value, message):
    if not value:
        raise ValueError(message)


def safe_path(value):
    require(isinstance(value, str) and len(value) <= 512, "Invalid payload path")
    parts = value.split("/")
    require(
        parts and all(
            re.fullmatch(r"[A-Za-z0-9_@+.-](?:[A-Za-z0-9_@+ .-]*[A-Za-z0-9_@+.-])?", part)
            and part not in (".", "..")
            and not part.endswith(".")
            and part.split(".")[0].rstrip(" ").casefold() not in RESERVED
            for part in parts
        ),
        "Unsafe or nonportable payload path",
    )
    require(parts[0] in ("bin", "app", "licenses"), "Payload must be under bin, app or licenses")
    require(not any(part.casefold() in (".env", ".git", "secrets", "state") for part in parts),
            "Runtime state and secrets must not be bundled")
    return PurePosixPath(value)


def read_regular(root, relative, maximum):
    path = root.joinpath(*relative.parts)
    for parent in (root, *[root.joinpath(*relative.parts[:i]) for i in range(1, len(relative.parts) + 1)]):
        info = parent.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "Symlinks and reparse points are not accepted")
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Payload must be an unaliased regular file")
    require(info.st_size <= maximum, "Payload exceeds size bound")
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    require(len(data) <= maximum and len(data) == info.st_size, "Payload changed or exceeds size bound")
    after = path.stat()
    require((info.st_ino, info.st_size, info.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns),
            "Payload changed during assembly")
    return data


def check_binary(data, platform, arch):
    """Read container/machine headers only; do not mistake this for admission."""
    if platform == "windows":
        require(len(data) >= 64 and data[:2] == b"MZ", "Expected a Windows PE image")
        offset = struct.unpack_from("<I", data, 0x3C)[0]
        require(offset >= 64 and offset + 24 <= len(data) and data[offset:offset + 4] == b"PE\0\0",
                "Invalid PE header")
        machine = struct.unpack_from("<H", data, offset + 4)[0]
        require(machine == {"x64": 0x8664, "arm64": 0xAA64}[arch], "PE architecture mismatch")
    else:
        require(len(data) >= 32 and data[:4] == b"\xcf\xfa\xed\xfe",
                "Expected a thin 64-bit Mach-O image; universal archives require explicit thinning")
        cpu = struct.unpack_from("<I", data, 4)[0]
        require(cpu == {"x64": 0x01000007, "arm64": 0x0100000C}[arch], "Mach-O architecture mismatch")


def assemble(staging: Path):
    require(staging.is_absolute(), "Use an absolute private staging path")
    # Do not resolve away a symlink before checking it.
    for path in (staging, *staging.parents):
        info = path.lstat()
        require(not path.is_symlink() and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "Staging ancestors must not be symlinks or reparse points")
    raw = read_regular(staging, PurePosixPath("bundle-input.json"), 8 * 1024 * 1024)
    lock = json.loads(raw)
    require(isinstance(lock, dict) and set(lock) == {
        "schema_version", "platform", "arch", "source_revision", "versions", "files",
    }, "Unexpected bundle input fields")
    require(type(lock["schema_version"]) is int and lock["schema_version"] == 1, "Unknown bundle input version")
    platform, arch = lock["platform"], lock["arch"]
    require(isinstance(platform, str) and isinstance(arch, str) and (platform, arch) in TARGETS, "Unknown target")
    require(isinstance(lock["source_revision"], str) and re.fullmatch(r"[0-9a-f]{40}", lock["source_revision"]),
            "An immutable PiPhi source revision is required")
    versions = lock["versions"]
    require(isinstance(versions, dict) and set(versions) == {"node", "mosquitto", "openssl"},
            "Declare exact runtime component versions")
    require(versions["mosquitto"] == "2.0.22", "Mosquitto version must match the reviewed baseline")
    require(isinstance(versions["node"], str) and re.fullmatch(r"24\.\d+\.\d+", versions["node"]),
            "Declare an exact Node 24 native-candidate version; do not copy the old Node 20 container runtime")
    require(isinstance(versions["openssl"], str) and re.fullmatch(r"\d+\.\d+\.\d+[a-z]?", versions["openssl"]),
            "Declare an exact OpenSSL version; declarations are not binary inspection")
    files = lock["files"]
    require(isinstance(files, list) and 1 <= len(files) <= MAX_FILES, "Invalid payload inventory")
    payload, records, total = {}, {}, 0
    aliases = set()
    directories = set()
    for item in files:
        require(isinstance(item, dict) and set(item) == {"path", "sha256", "source_url", "license"},
                "Every payload file needs a hash, source and bundled license")
        path = safe_path(item["path"])
        name = path.as_posix()
        parents = {parent.as_posix().casefold() for parent in path.parents if parent.as_posix() != "."}
        require(name.casefold() not in aliases and name.casefold() not in directories and not (parents & aliases),
                "Duplicate/case-aliased or file/directory-conflicting payload path")
        aliases.add(name.casefold())
        directories.update(parents)
        require(isinstance(item["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]),
                "Invalid payload hash")
        require(isinstance(item["source_url"], str) and re.fullmatch(r"https://[^\s\x00-\x1f]+", item["source_url"]),
                "Payload source must be HTTPS")
        source = urlsplit(item["source_url"])
        require(source.hostname and not source.username and not source.password and not source.query and not source.fragment,
                "Use a public source URL without credentials, query secrets or fragments")
        license_path = safe_path(item["license"]).as_posix()
        require(license_path.startswith("licenses/"), "License must be bundled under licenses")
        data = read_regular(staging, path, min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - total))
        total += len(data)
        require(hashlib.sha256(data).hexdigest() == item["sha256"], "Payload hash mismatch")
        if name.startswith("bin/"):
            require(path.suffix.lower() in (".exe", ".dll") if platform == "windows" else path.suffix in ("", ".dylib"),
                    "Unexpected native binary filename")
            check_binary(data, platform, arch)
        payload[name] = data
        records[name] = {**item, "bytes": len(data)}
    for name, record in records.items():
        require(record["license"] in payload and bool(payload[record["license"]]), "Missing or empty bundled license")
    suffix = ".exe" if platform == "windows" else ""
    required = {
        *(f"bin/{name}{suffix}" for name in ("node", "mosquitto", "mosquitto_passwd")),
        *(f"app/dist/src/{name}.js" for name in APP_MODULES),
        "app/package.json", "app/node_modules/mqtt/package.json",
    }
    require(required <= payload.keys(), "Missing broker, password tool, Node, compiled PiPhi modules or MQTT dependency")
    for name in ("app/package.json", "app/node_modules/mqtt/package.json"):
        metadata = json.loads(payload[name])
        require(isinstance(metadata, dict), "Invalid package metadata")
        expected_name = "piphi-mqtt-broker" if name == "app/package.json" else "mqtt"
        require(metadata.get("name") == expected_name, "Unexpected package identity")
        require(bool(metadata.get("version")), "Package version required")
    require(json.loads(payload["app/package.json"]).get("version") == "0.4.2",
            "PiPhi package version must match the reviewed baseline")
    manifest = {
        "schema_version": 1, "package": "piphi-mqtt-broker", "version": "0.4.2",
        "platform": platform, "arch": arch, "source_revision": lock["source_revision"],
        "declared_runtime_versions": versions,
        "input_lock_sha256": hashlib.sha256(raw).hexdigest(),
        "verification": "file-hashes-and-machine-headers-only",
        "runtime_qualified": False, "signed": False, "installable": False,
        "development_control_contract": json.loads(
            (Path(__file__).resolve().parents[1] / "contracts/mqtt-worker-control.v1.schema.json").read_text(encoding="utf-8")
        )["start"]["properties"]["contract"]["const"],
        "files": [records[name] for name in sorted(records)],
    }
    # Freeze verified bytes before producing an archive; never reread mutable
    # source files while writing it.
    payload["bundle-manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(payload):
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if name.startswith("bin/") else 0o644
            entry.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(entry, payload[name])
    return output.getvalue(), manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.absolute()
    require(output.suffix == ".zip", "Candidate archive must use .zip")
    require(not output.exists(), "Refuse to overwrite an existing archive")
    require(not output.is_relative_to(args.staging.absolute()), "Output must be outside staging")
    data, manifest = assemble(args.staging)
    # Exclusive creation protects an existing output even if it appeared during
    # validation. No parent directories or host state are provisioned.
    with output.open("xb") as stream:
        stream.write(data)
    print(json.dumps({
        "path": str(output), "sha256": hashlib.sha256(data).hexdigest(),
        "platform": manifest["platform"], "arch": manifest["arch"],
        "files": len(manifest["files"]), "runtime_qualified": False,
    }))


if __name__ == "__main__":
    main()
