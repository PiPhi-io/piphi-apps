from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def validate_release(tag: str, root: Path = ROOT) -> list[str]:
    if not re.fullmatch(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", tag):
        return ["Release tag must be vMAJOR.MINOR.PATCH"]
    version = tag[1:]
    manifest = json.loads((root / "src/manifest.json").read_text())
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    app = json.loads((root / "piphi-app.json").read_text())
    experience = json.loads((root / "experiences/devices/package.source.json").read_text())
    expected_image = f"ghcr.io/piphi-io/aqara-open-api:{version}"
    values = {
        "manifest.version": manifest.get("version"),
        "project.version": project.get("version"),
        "piphi-app version": app["packages"][0].get("version"),
        "experience version": experience["identity"].get("version"),
    }
    errors = [f"{name} must be {version}; got {value!r}" for name, value in values.items() if value != version]
    if manifest["runtime"]["linux"]["container"].get("image") != expected_image:
        errors.append(f"manifest image must be {expected_image}")
    marketplace = manifest.get("marketplace", {})
    expected_governance = {
        "schema_version": 1,
        "publication_status": "stable",
        "rollout_percent": 100,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
    if marketplace.get("quality_tier") != "bronze":
        errors.append("marketplace quality tier must remain bronze")
    if marketplace.get("governance") != expected_governance:
        errors.append("marketplace governance must preserve stable/100%, active, and qualification unverified exactly")
    if set(manifest.get("commands", {})) != {"refresh"}:
        errors.append("release must remain read-only except refresh")
    return errors


if __name__ == "__main__":
    failures = validate_release(sys.argv[1] if len(sys.argv) == 2 else "")
    if failures:
        raise SystemExit("\n".join(failures))
    print("Aqara release contract is exact.")
