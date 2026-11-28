from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def validate_release(tag: str, root: Path = ROOT) -> list[str]:
    if not re.fullmatch(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", tag):
        return ["Release tag must be vMAJOR.MINOR.PATCH"]
    version = tag[1:]
    manifest = json.loads((root / "src/manifest.json").read_text())
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    app_meta = json.loads((root / "piphi-app.json").read_text())
    tree = ast.parse((root / "src/piphi_network_tesla_ev/app.py").read_text())
    runtime_version = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "INTEGRATION_VERSION" for target in node.targets)
    )
    expected_image = f"ghcr.io/piphi-io/tesla-ev:{version}"
    values = {
        "manifest.version": manifest.get("version"),
        "project.version": project.get("version"),
        "runtime version": runtime_version,
        "piphi-app version": app_meta["packages"][0].get("version"),
    }
    errors = [f"{name} must be {version}; got {value!r}" for name, value in values.items() if value != version]
    if manifest["runtime"]["linux"]["container"].get("image") != expected_image:
        errors.append(f"manifest image must be {expected_image}")
    governance = manifest.get("marketplace", {}).get("governance", {})
    expected_governance = {
        "publication_status": "stable",
        "rollout_percent": 100,
        "lifecycle_status": "active",
    }
    for key, expected in expected_governance.items():
        if governance.get(key) != expected:
            errors.append(f"marketplace governance {key} must remain {expected!r}")
    if manifest.get("marketplace", {}).get("quality_tier") != "bronze":
        errors.append("marketplace quality tier must remain bronze")
    if governance.get("qualification", {}).get("status") != "unverified":
        errors.append("marketplace qualification must remain unverified")
    return errors


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/check_release.py vMAJOR.MINOR.PATCH")
    failures = validate_release(sys.argv[1])
    if failures:
        raise SystemExit("\n".join(failures))
    print(f"Tesla EV release metadata matches {sys.argv[1]}.")
