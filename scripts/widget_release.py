"""Validate the signed experience pair produced by build_experience.py."""

import base64
import hashlib
import io
import json
import re
from pathlib import Path
from zipfile import ZipFile

from app_tooling import decode_contract


# Public Ed25519 verification key from Core widgets/first_party_trust.py.
# Both current experience builders select piphi-release-1.
PUBLIC_KEYS = {"piphi-release-1": "y0hAckzYIMGjpJbJ4qTWcCAfYgTizTjZ4cF9SYHkbiI="}


def _document(raw):
    value = decode_contract(raw)
    if not isinstance(value, dict):
        raise ValueError("expected a widget JSON object")
    return value


def _verify_signature(manifest):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    artifact = manifest["artifact"]
    key_id = artifact.get("key_id")
    if not isinstance(key_id, str) or key_id not in PUBLIC_KEYS:
        raise ValueError("unsupported widget signing key")
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEYS[key_id]))
    unsigned = manifest | {"artifact": artifact | {"signature": None}}
    payload = json.dumps(unsigned, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    try:
        signature = base64.b64decode(artifact.get("signature"), validate=True)
        key.verify(signature, b"piphi-widget-package-manifest-v1\0" + payload.encode())
    except (InvalidSignature, TypeError, ValueError) as exc:
        raise ValueError("invalid widget signature") from exc


def widget_artifact(directory: Path, source: Path, package: dict, digest: str) -> dict:
    identity = _document(source.read_bytes()).get("identity")
    if not isinstance(identity, dict):
        raise ValueError("missing widget source identity")
    slug = identity.get("package_id")
    version = package["version"]
    if (
        identity.get("publisher_id") != "io.piphi"
        or not isinstance(slug, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug)
        or f"io.piphi.{slug}" != package["id"]
        or identity.get("version") != version
    ):
        raise ValueError("widget source identity does not match release")

    archive = directory / f"{slug}-{version}.zip"
    sidecar = directory / f"{slug}-{version}.manifest.json"
    if (
        directory.is_symlink()
        or {p.name for p in directory.iterdir()} != {archive.name, sidecar.name}
        or any(p.is_symlink() or not p.is_file() for p in (archive, sidecar))
    ):
        raise ValueError("expected exactly one matching widget ZIP and manifest pair")
    if archive.stat().st_size > 5 * 1024 * 1024 or sidecar.stat().st_size > 256 * 1024:
        raise ValueError("widget exceeds Core size limits")
    manifest = _document(sidecar.read_bytes())
    if manifest.get("identity") != identity:
        raise ValueError("widget manifest identity does not match source")
    artifact = manifest.get("artifact")
    if not isinstance(artifact, dict) or artifact.get("media_type") != "application/vnd.piphi.widget-package+zip":
        raise ValueError("unsupported widget media type")
    raw = archive.read_bytes()
    actual = "sha256:" + hashlib.sha256(raw).hexdigest()
    if digest != actual or artifact.get("digest") != actual:
        raise ValueError("widget ZIP digest mismatch")
    if type(artifact.get("size_bytes")) is not int or artifact["size_bytes"] != len(raw):
        raise ValueError("widget ZIP size mismatch")

    with ZipFile(io.BytesIO(raw)) as bundle:
        members = bundle.namelist()
        if members.count("package.source.json") != 1 or len(set(members)) != len(members):
            raise ValueError("missing or ambiguous widget ZIP source")
        if bundle.getinfo("package.source.json").file_size > 256 * 1024:
            raise ValueError("oversized widget ZIP source")
        embedded = _document(bundle.read("package.source.json"))
        if embedded != {k: v for k, v in manifest.items() if k != "artifact"}:
            raise ValueError("widget ZIP source does not match manifest")
    _verify_signature(manifest)
    return {"release_asset": archive.name, "manifest_asset": sidecar.name, "integrity": actual}
