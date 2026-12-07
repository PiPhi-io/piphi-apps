"""Offline native MQTT dependency audit and staging; never install or execute."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import struct
from urllib.parse import urlsplit

from package_mqtt_native import APP_MODULES, MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, read_regular, require, safe_path

# In-box Windows components only. A build spec explicitly selects its subset;
# it cannot silently classify VC runtimes or other redistributables as in-box.
WINDOWS_SYSTEM_DLLS = {
    "advapi32.dll", "bcrypt.dll", "crypt32.dll", "dbghelp.dll", "dnsapi.dll",
    "iphlpapi.dll", "kernel32.dll", "msvcrt.dll", "ntdll.dll", "ole32.dll",
    "oleaut32.dll", "psapi.dll", "rpcrt4.dll", "secur32.dll", "shell32.dll",
    "shlwapi.dll", "user32.dll", "userenv.dll", "version.dll", "winhttp.dll",
    "winmm.dll", "ws2_32.dll", "mscoree.dll",
}


def public_url(value):
    require(isinstance(value, str) and re.fullmatch(r"https://[^\s\x00-\x1f]+", value), "Public HTTPS source required")
    parsed = urlsplit(value)
    require(parsed.hostname and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment,
            "Public source must not contain credentials, query or fragment")
    return value


def regular(root: Path, relative: str) -> bytes:
    safe_path("app/" + relative)
    try:
        require(root.is_absolute(), "Absolute input directory required")
        for ancestor in (root, *root.parents):
            directory(ancestor)
        return read_regular(root, PurePosixPath(relative), MAX_FILE_BYTES)
    except OSError as error:
        raise ValueError(f"Missing or unreadable input: {relative}") from error


def directory(path: Path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & 0x400), "Directory must not be a link or reparse point")


def production_packages(lock: dict) -> list[str]:
    require(isinstance(lock, dict) and lock.get("lockfileVersion") == 3
            and isinstance(lock.get("packages"), dict), "Expected npm lockfile v3")
    paths = []
    for path, metadata in lock["packages"].items():
        require(isinstance(metadata, dict), "Invalid lock package")
        if not path or metadata.get("dev"):
            continue
        require(isinstance(path, str) and re.fullmatch(
            r"node_modules/(?:@[^/]+/)?[^/]+(?:/node_modules/(?:@[^/]+/)?[^/]+)*", path),
            "Invalid installed package path")
        safe_path("app/" + path)
        require(not metadata.get("link"), "Linked packages are not accepted")
        public_url(metadata.get("resolved"))
        require(isinstance(metadata.get("version"), str) and metadata["version"], "Exact package version required")
        require(isinstance(metadata.get("integrity"), str) and metadata["integrity"].startswith("sha512-"),
                "npm SHA-512 integrity declaration required")
        paths.append(path)
    require(len(paths) <= MAX_FILES and len({path.casefold() for path in paths}) == len(paths),
            "Too many or case-aliased packages")
    return sorted(paths)


def inventory_npm(app_root: Path, lock: dict) -> dict:
    packages, files, aliases = [], [], set()
    total = 0
    for relative in production_packages(lock):
        metadata = lock["packages"][relative]
        installed = json.loads(regular(app_root, relative + "/package.json"))
        name = relative.rsplit("node_modules/", 1)[1]
        require(isinstance(installed, dict) and installed.get("name") == metadata.get("name", name)
                and installed.get("version") == metadata["version"], f"Installed package identity mismatch: {relative}")
        for field in ("dependencies", "optionalDependencies", "peerDependencies", "peerDependenciesMeta"):
            require(installed.get(field, {}) == metadata.get(field, {}), f"Installed dependency metadata mismatch: {relative}")
        notices = []
        pending = [app_root / relative]
        while pending:
            folder = pending.pop()
            directory(folder)
            for path in sorted(folder.iterdir()):
                # Each locked dependency is inventoried separately; never copy
                # a parent's nested node_modules (or npm's .bin links).
                if path.name == "node_modules":
                    continue
                item = path.relative_to(app_root).as_posix()
                safe_path("app/" + item)
                info = path.lstat()
                require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                        "Package link or reparse point rejected")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    continue
                data = regular(app_root, item)
                require(item.casefold() not in aliases, "Case-aliased package file")
                aliases.add(item.casefold())
                total += len(data)
                require(len(files) < MAX_FILES and total <= MAX_TOTAL_BYTES, "npm inventory exceeds bounds")
                files.append({"path": item, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                              "package": relative})
                if re.match(r"^(licen[cs]e|notice|copying|copyright|authors)([._-]|$)", path.name, re.I):
                    notices.append(item)
        packages.append({"path": relative, "name": installed["name"], "version": installed["version"],
                         "source_url": metadata["resolved"], "integrity_declared": metadata["integrity"],
                         "license_declared": installed.get("license", metadata.get("license")),
                         "notices": sorted(notices)})
    return {"packages": packages, "files": sorted(files, key=lambda entry: entry["path"]),
            "dependency_edges": npm_edges(app_root, lock, {package["path"] for package in packages}),
            "integrity_verification": "installed-file-hashes; npm-tarball-integrity-is-declared-only"}


def npm_edges(app_root: Path, lock: dict, selected: set[str]) -> list[dict]:
    edges = []
    for owner in ["", *sorted(selected)]:
        metadata = lock["packages"].get(owner, {})
        peers = metadata.get("peerDependencies", {})
        dependencies = metadata.get("dependencies", {})
        optional = metadata.get("optionalDependencies", {})
        peer_meta = metadata.get("peerDependenciesMeta", {})
        require(all(isinstance(value, dict) for value in (peers, dependencies, optional, peer_meta)),
                "Invalid runtime dependency metadata")
        for name in sorted(peers.keys() | dependencies.keys() | optional.keys()):
            require(isinstance(name, str) and re.fullmatch(r"(?:@[A-Za-z0-9_+.-]+/)?[A-Za-z0-9_+.-]+", name),
                    "Invalid runtime dependency name")
            is_optional = name in optional or (
                name not in dependencies and bool(peer_meta.get(name, {}).get("optional"))
            )
            resolved = None
            folder = PurePosixPath(owner or ".")
            for parent in (folder, *folder.parents):
                if parent.name == "node_modules":
                    continue
                candidate = (parent / "node_modules" / name).as_posix()
                try:
                    (app_root / candidate).lstat()
                except FileNotFoundError:
                    continue
                require(candidate in selected, f"Unlisted/non-production dependency shadows runtime resolution: {candidate}")
                resolved = candidate
                break
            require(resolved or is_optional, f"Missing required production dependency: {owner or 'app'} -> {name}")
            edges.append({"package": owner, "dependency": name, "resolved": resolved, "optional": is_optional})
    return edges


def pe_imports(data: bytes) -> list[str]:
    """Read x64 PE import names, including RVA-based delay imports. No loading."""
    from package_mqtt_native import check_binary
    check_binary(data, "windows", "x64")

    def unpack(fmt, offset):
        require(0 <= offset <= len(data) - struct.calcsize(fmt), "Truncated PE table")
        return struct.unpack_from(fmt, data, offset)

    pe = unpack("<I", 0x3C)[0]
    section_count = unpack("<H", pe + 6)[0]
    optional_size = unpack("<H", pe + 20)[0]
    optional = pe + 24
    require(1 <= section_count <= 96 and optional_size >= 112 and optional + optional_size <= len(data),
            "Unsupported PE headers")
    require(unpack("<H", optional)[0] == 0x20B, "Expected PE32+ optional header")
    headers_size = unpack("<I", optional + 60)[0]
    directory_count = unpack("<I", optional + 108)[0]
    require(directory_count <= 16 and 112 + directory_count * 8 <= optional_size, "Invalid PE directories")
    sections = []
    for index in range(section_count):
        entry = optional + optional_size + index * 40
        require(entry + 40 <= len(data), "Truncated PE section")
        virtual_size, rva, raw_size, raw_offset = unpack("<IIII", entry + 8)
        require(raw_offset + raw_size <= len(data), "Truncated PE section bytes")
        sections.append((rva, max(virtual_size, raw_size), raw_offset, raw_size))

    def location(rva, length):
        require(rva > 0 and length > 0 and rva + length <= 0x100000000, "Invalid PE RVA")
        candidates = []
        if rva < headers_size and rva + length <= min(headers_size, len(data)):
            candidates.append(rva)
        for start, size, offset, raw_size in sections:
            if start <= rva < start + size and rva + length <= start + raw_size:
                candidates.append(offset + rva - start)
        require(len(candidates) == 1, "Unmapped or ambiguous PE RVA")
        return candidates[0]

    def dll_name(rva):
        result = bytearray()
        for count in range(256):
            byte = data[location(rva + count, 1)]
            if byte == 0:
                break
            result.append(byte)
        else:
            raise ValueError("Unterminated PE import name")
        try:
            value = result.decode("ascii").lower()
        except UnicodeError as error:
            raise ValueError("Invalid PE import name") from error
        require(re.fullmatch(r"[a-z0-9_+.-]+\.(dll|exe)", value) and ".." not in value, "Unsafe PE import name")
        return value

    imports = set()
    for index, width in ((1, 20), (13, 32)):
        if index >= directory_count:
            continue
        rva, size = unpack("<II", optional + 112 + index * 8)
        if not rva and not size:
            continue
        require(rva and width <= size <= width * 4096 and size % width == 0, "Invalid PE import directory")
        terminated = False
        for offset in range(0, size, width):
            start = location(rva + offset, width)
            fields = unpack("<" + "I" * (width // 4), start)
            if not any(fields):
                terminated = True
                break
            if index == 13:
                require(fields[0] == 1, "Unsupported PE delay import addressing")
                name_rva = fields[1]
            else:
                name_rva = fields[3]
            imports.add(dll_name(name_rva))
        require(terminated, "Unterminated PE import directory")
    return sorted(imports)


def audit_native(payload_root: Path, system_dlls: set[str]) -> dict:
    directory(payload_root)
    payload = {}
    for path in sorted(payload_root.iterdir()):
        require(path.suffix.lower() in (".exe", ".dll"), "Unexpected native payload file")
        name = path.name.lower()
        require(name not in payload, "Case-aliased native file")
        payload[name] = regular(payload_root, path.name)
    return audit_native_bytes(payload, system_dlls)


def audit_native_bytes(payload: dict[str, bytes], system_dlls: set[str]) -> dict:
    system = {name.lower() for name in system_dlls}
    require(system <= WINDOWS_SYSTEM_DLLS, "Invalid system DLL policy: redistributables are not Windows in-box components")
    missing, api_sets, edges = [], set(), []
    for name, data in sorted(payload.items()):
        for imported in pe_imports(data):
            if imported in payload:
                kind = "bundled"
            elif re.fullmatch(r"(api|ext)-ms-win-[a-z0-9-]+-l\d+-\d+-\d+\.dll", imported):
                kind = "windows-api-set"
                api_sets.add(imported)
            elif imported in system:
                kind = "declared-windows-system"
            else:
                kind = "missing"
                missing.append({"importer": name, "name": imported})
            edges.append({"importer": name, "name": imported, "resolution": kind})
    return {"imports": edges, "missing": missing, "api_sets": sorted(api_sets),
            "system_dlls": sorted(system),
            "limits": "Static normal/delay PE imports only; dynamic loading and OS API-set availability require runtime checks."}


def audit_inputs(spec: dict) -> dict:
    return collect_inputs(spec)[2]


def prepare_staging(spec: dict, output: Path) -> dict:
    require(output.is_absolute() and not output.exists(), "Staging output must be absolute and new")
    for ancestor in (output.parent, *output.parent.parents):
        directory(ancestor)
    payload, records, report = collect_inputs(spec)
    require(not report["blockers"], "Staging has unresolved blockers; run --audit to inspect")
    lock = {key: spec[key] for key in ("schema_version", "platform", "arch", "source_revision", "versions")}
    lock["files"] = [records[name] for name in sorted(records)]
    payload["bundle-input.json"] = json_bytes(lock)
    output.mkdir()  # Exclusive; never merge with an existing tree.
    for name, data in sorted(payload.items()):
        target = output.joinpath(*PurePosixPath(name).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
    return report


def json_bytes(value) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def absolute_file(value) -> bytes:
    require(isinstance(value, str), "Absolute local input file required")
    path = Path(value)
    require(path.is_absolute(), "Absolute local input file required")
    return regular(path.parent, path.name)


def collect_inputs(spec: dict):
    require(isinstance(spec, dict) and set(spec) == {
        "schema_version", "platform", "arch", "source_revision", "versions", "app_root",
        "native_files", "licenses", "app_license", "system_dlls", "npm_notices",
    }, "Unexpected staging specification fields")
    require(type(spec["schema_version"]) is int and spec["schema_version"] == 1, "Unknown staging specification")
    require((spec["platform"], spec["arch"]) == ("windows", "x64"), "Staging currently supports Windows x64 only")
    require(isinstance(spec["source_revision"], str) and re.fullmatch(r"[a-f0-9]{40}", spec["source_revision"]),
            "Immutable source revision required")
    versions = spec["versions"]
    require(isinstance(versions, dict) and set(versions) == {"node", "mosquitto", "openssl"}
            and isinstance(versions["node"], str) and re.fullmatch(r"24\.\d+\.\d+", versions["node"])
            and versions["mosquitto"] == "2.0.22"
            and isinstance(versions["openssl"], str) and re.fullmatch(r"\d+\.\d+\.\d+[a-z]?", versions["openssl"]),
            "Exact supported runtime versions required")
    require(isinstance(spec["system_dlls"], list) and all(isinstance(name, str) for name in spec["system_dlls"]),
            "Explicit system DLL policy required")
    require(isinstance(spec["licenses"], dict) and isinstance(spec["npm_notices"], dict), "License mappings required")
    require(isinstance(spec["app_root"], str) and Path(spec["app_root"]).is_absolute(), "Absolute application root required")
    app = Path(spec["app_root"])
    lock_bytes = regular(app, "package-lock.json")
    lock = json.loads(lock_bytes)
    npm = inventory_npm(app, lock)
    app_metadata = json.loads(regular(app, "package.json"))
    require(isinstance(app_metadata, dict) and app_metadata.get("name") == "piphi-mqtt-broker"
            and isinstance(app_metadata.get("version"), str)
            and re.fullmatch(r"\d+\.\d+\.\d+", app_metadata["version"]), "Unexpected application identity")
    require(app_metadata.get("dependencies", {}) == lock["packages"].get("", {}).get("dependencies", {}),
            "Application dependencies differ from lockfile")

    payload, records, blockers, license_paths = {}, {}, [], {}
    total = 0
    aliases = set()

    def add(name, data, source, license_path):
        nonlocal total
        safe_path(name)
        require(name.casefold() not in aliases, "Duplicate or case-aliased staging path")
        aliases.add(name.casefold())
        total += len(data)
        require(len(payload) < MAX_FILES and len(data) <= MAX_FILE_BYTES and total <= MAX_TOTAL_BYTES,
                "Staging exceeds payload bounds")
        payload[name] = data
        records[name] = {"path": name, "sha256": hashlib.sha256(data).hexdigest(),
                         "source_url": public_url(source), "license": license_path}

    def add_notices(key, entries):
        require(isinstance(key, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", key), "Invalid license mapping key")
        require(key not in license_paths, "Duplicate license mapping")
        require(isinstance(entries, list) and 1 <= len(entries) <= 100, "License mapping needs notice files")
        paths = []
        for index, (basename, data, source) in enumerate(entries):
            # Microsoft's original installer RTF ends in one NUL. Preserve
            # those bytes, rather than rewriting the upstream legal notice.
            text = data[:-1] if data.startswith(b"{\\rtf") and data.endswith(b"\0") else data
            require(text.strip() and b"\0" not in text, "License/notice text must be nonempty text")
            paths.append((f"licenses/{key}/{index:02d}-{basename}", data, source))
        primary = paths[0][0]
        for name, data, source in paths:
            add(name, data, source, primary)
        license_paths[key] = primary
        return primary

    for key, value in sorted(spec["licenses"].items()):
        require(isinstance(value, dict) and set(value) == {"files"} and isinstance(value["files"], list),
                "Invalid supplied license mapping")
        entries = []
        for entry in value["files"]:
            require(isinstance(entry, dict) and set(entry) == {"input", "source_url"}, "Invalid notice input")
            entries.append((Path(entry["input"]).name, absolute_file(entry["input"]), public_url(entry["source_url"])))
        add_notices(key, entries)

    app_license = license_paths.get(spec["app_license"]) if isinstance(spec["app_license"], str) else None
    warnings = []
    revision_url = "https://github.com/PiPhi-io/piphi-apps/tree/" + spec["source_revision"]
    if not app_license:
        warnings.append("PiPhi redistribution terms are not asserted by this operator bundle")
        app_license = add_notices("piphi-source", [(
            "SOURCE-NOTICE.txt",
            ("PiPhi MQTT application source: " + revision_url +
             "\nThis is a source provenance notice, not a redistribution grant.\n").encode(),
            revision_url,
        )])
    for name in ("package.json", *(f"dist/src/{module}.js" for module in APP_MODULES)):
        add("app/" + name, regular(app, name), revision_url, app_license)
    add("app/start-native.cmd", regular(app, "scripts/start-native.cmd"), revision_url, app_license)

    npm_paths = {package["path"] for package in npm["packages"]}
    require(set(spec["npm_notices"]) <= npm_paths, "Notice override names an unknown production package")
    npm_licenses = {}
    for index, package in enumerate(npm["packages"]):
        key = package["path"]
        override = spec["npm_notices"].get(key)
        if override is not None:
            license_path = license_paths.get(override) if isinstance(override, str) else None
            require(license_path, "npm notice override references a missing license mapping")
        elif package["notices"]:
            license_path = add_notices(f"npm-{index:04d}", [
                (Path(path).name, regular(app, path), package["source_url"]) for path in package["notices"]
            ])
        else:
            license_path = None
            blockers.append(f"Missing license/notice text: {key}")
        npm_licenses[key] = license_path
        package["bundled_notice"] = license_path
    package_sources = {package["path"]: package["source_url"] for package in npm["packages"]}
    for entry in npm["files"]:
        data = regular(app, entry["path"])
        require(hashlib.sha256(data).hexdigest() == entry["sha256"], "npm input changed during collection")
        add("app/" + entry["path"], data, package_sources[entry["package"]], npm_licenses[entry["package"]])

    require(isinstance(spec["native_files"], list) and 3 <= len(spec["native_files"]) <= 256, "Native file inventory required")
    native = {}
    for entry in spec["native_files"]:
        require(isinstance(entry, dict) and set(entry) == {"input", "name", "sha256", "source_url", "license"},
                "Invalid native file entry")
        name = entry["name"]
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_+.-]+\.(exe|dll)", name)
                and (name.endswith(".dll") or name in ("node.exe", "mosquitto.exe", "mosquitto_passwd.exe", "piphi-mqtt.exe")),
                "Only broker/runtime executables and DLLs are accepted, not installers")
        require(name.lower() not in native, "Case-aliased native file")
        data = absolute_file(entry["input"])
        require(isinstance(entry["sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
                and hashlib.sha256(data).hexdigest() == entry["sha256"], "Native input hash mismatch")
        native[name.lower()] = data
        license_path = license_paths.get(entry["license"]) if isinstance(entry["license"], str) else None
        if not license_path:
            blockers.append(f"Missing native license/notice mapping: {name}")
        add("bin/" + name, data, entry["source_url"], license_path)
    require({"node.exe", "mosquitto.exe", "mosquitto_passwd.exe"} <= native.keys(), "Missing native executable")
    native_report = audit_native_bytes(native, set(spec["system_dlls"]))
    blockers.extend(f"Missing DLL: {entry['importer']} -> {entry['name']}" for entry in native_report["missing"])
    report = {
        "schema_version": 1, "platform": spec["platform"], "arch": spec["arch"],
        "source_revision_declared": spec["source_revision"], "versions_declared": versions,
        "lockfile_sha256": hashlib.sha256(lock_bytes).hexdigest(),
        "npm": npm, "native": native_report, "blockers": sorted(blockers),
        "warnings": warnings,
        "signed": False, "installable": False, "runtime_qualified": False,
        "license_review": "Notice presence/mapping only; not a legal determination or redistribution grant.",
    }
    add("app/dependency-inventory.json", json_bytes(report), revision_url, app_license)
    return payload, records, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--audit", action="store_true")
    mode.add_argument("--output", type=Path)
    args = parser.parse_args()
    spec = json.loads(absolute_file(str(args.spec)))
    report = audit_inputs(spec) if args.audit else prepare_staging(spec, args.output)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
