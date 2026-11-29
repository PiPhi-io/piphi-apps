#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_GOVERNANCE = {
    "schema_version": 1,
    "publication_status": "draft",
    "rollout_percent": 0,
    "lifecycle_status": "active",
    "qualification": {"status": "unverified"},
}


def validate_release(tag: str, root: Path = ROOT) -> list[str]:
    if not re.fullmatch(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", tag):
        return ["Release tag must be vMAJOR.MINOR.PATCH"]
    version = tag[1:]
    manifest = json.loads((root / "manifest.json").read_text())
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    app = json.loads((root / "piphi-app.json").read_text())
    experience = json.loads((root / "experiences/rates/package.source.json").read_text())
    expected_image = f"ghcr.io/piphi-io/piphi-network-octopus-energy:{version}"
    values = {
        "manifest.version": manifest.get("version"),
        "project.version": project.get("version"),
        "piphi-app version": app["packages"][0].get("version"),
        "experience version": experience["identity"].get("version"),
    }
    errors = [f"{name} must be {version}; got {value!r}" for name, value in values.items() if value != version]
    if manifest.get("image") != expected_image or manifest["runtime"]["linux"]["container"].get("image") != expected_image:
        errors.append(f"manifest images must be {expected_image}")
    marketplace = manifest.get("marketplace", {})
    if marketplace.get("quality_tier") != "unrated":
        errors.append("marketplace quality tier must remain unrated")
    if marketplace.get("governance") != EXPECTED_GOVERNANCE:
        errors.append("governance must preserve draft/0%, active, and qualification unverified exactly")
    if set(manifest.get("commands", {})) != {"refresh"}:
        errors.append("release must remain read-only except refresh")
    if manifest.get("onboarding", {}).get("mode") != "manual":
        errors.append("public tariff onboarding must remain manual, not account-based")
    return errors


if __name__ == "__main__":
    failures = validate_release(sys.argv[1] if len(sys.argv) == 2 else "")
    if failures:
        raise SystemExit("\n".join(failures))
    print("Octopus Energy release contract is exact.")
