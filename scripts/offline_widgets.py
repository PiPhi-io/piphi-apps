"""Build unsigned standalone widget ZIPs against a local Core checkout."""

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
CORE = Path(os.environ.get("PIPHI_CORE_ROOT", ROOT.parent / "PiPhi-Network-Core"))
sys.path.insert(0, str(CORE / "src/piphi_network_core"))

from integrations.contract_json import decode_contract  # noqa: E402
from widgets.artifact_store import MAX_MANIFEST_BYTES, install_verified_archive  # noqa: E402
from widgets.package_contract import InstalledWidgetPackageManifest  # noqa: E402


class WidgetSource(InstalledWidgetPackageManifest):
    """Apply Core's defaults before the archive digest exists."""

    artifact: None = None


def canonical(document):
    return (json.dumps(document, sort_keys=True, ensure_ascii=False, allow_nan=False,
                       separators=(",", ":")) + "\n").encode()


def archive_bytes(app, source):
    assets = {widget.entry for widget in source.widgets if widget.entry}
    assets.update(theme.stylesheet for widget in source.widgets for theme in widget.themes)
    members = {"package.source.json": canonical(
        source.model_dump(mode="json", by_alias=True, exclude={"artifact"})
    )}
    for name in sorted(assets):
        if not re.fullmatch(r"(?:assets|themes|dist)/[A-Za-z0-9_-]+\.(?:m?js|css)", name):
            raise ValueError("unsupported widget asset path")
        path = app / name
        if path.resolve() != path.absolute() or not path.is_file():
            raise ValueError(f"missing or linked asset: {name}")
        members[name] = path.read_bytes().replace(b"\r\n", b"\n")
    output = io.BytesIO()
    with ZipFile(output, "w") as bundle:
        for name, payload in members.items():
            # Stored bytes avoid compressor drift; fix platform, permissions and time.
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o644 << 16
            bundle.writestr(info, payload)
    return output.getvalue()


def build(app, package, output):
    if package["manifest"] != "package.source.json":
        raise ValueError("missing installed package source; legacy widget manifest only")
    path = app / package["manifest"]
    if path.resolve() != path.absolute():
        raise ValueError("linked package source")
    document = decode_contract(path.read_bytes())
    if not isinstance(document, dict) or "artifact" in document:
        raise ValueError("expected an unsealed widget source")
    if "runtime_contract" in document:
        if canonical(document.pop("runtime_contract")) != canonical(
            {"version": 1, "port_binding": "not_applicable"}
        ):
            raise ValueError("unexpected widget runtime contract")
    document.pop("marketplace", None)
    source = WidgetSource.model_validate(document, strict=True)
    identity = source.identity
    if (identity.publisher_id != "io.piphi"
            or package["id"] != f"io.piphi.{identity.package_id}"
            or package["version"] != identity.version
            or package["type"] != "widget" or package["artifact"]["kind"] != "widget"):
        raise ValueError("widget package identity, version or kind mismatch")
    if not source.supports_current_widget_sdk():
        raise ValueError(f"Core does not host SDK {source.sdk_version_range}")
    raw = archive_bytes(app, source)
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    manifest = InstalledWidgetPackageManifest.model_validate({
        **document, "artifact": {"digest": digest, "size_bytes": len(raw)}
    }, strict=True)
    sidecar = canonical(manifest.model_dump(mode="json", by_alias=True))
    if len(sidecar) > MAX_MANIFEST_BYTES:
        raise ValueError("oversized widget manifest")
    with tempfile.TemporaryDirectory() as store:
        install_verified_archive(manifest, raw, root=Path(store))
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{identity.package_id}-{identity.version}.zip"
    with ExitStack() as rollback:
        for target, data in ((archive, raw), (archive.with_suffix(".manifest.json"), sidecar)):
            with target.open("xb") as stream:
                rollback.callback(target.unlink)
                stream.write(data)
        rollback.pop_all()
    return {"archive": archive.name, "digest": digest, "size_bytes": len(raw), "signed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--package")
    args = parser.parse_args()
    rows = []
    for pointer in sorted((ROOT / "apps/widgets").glob("*/piphi-app.json")):
        for package in decode_contract(pointer.read_bytes())["packages"]:
            if args.package and args.package != package["id"]:
                continue
            try:
                result = build(pointer.parent, package, args.output)
            except (OSError, ValueError) as error:
                result = {"blocked": str(error)}
            rows.append({"id": package["id"], **result})
    if not rows:
        parser.error("no matching widgets")
    print(json.dumps(rows, indent=2))
    return int(any("blocked" in row for row in rows))


if __name__ == "__main__":
    sys.exit(main())
