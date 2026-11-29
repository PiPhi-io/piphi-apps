#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path: str) -> dict:
    value = json.loads((ROOT / path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError(f"{path} must contain an object")
    return value


def main() -> None:
    app = load("piphi-app.json")
    manifest = load("src/manifest.json")
    quality = load("quality-scale.yaml")
    version = app["packages"][0]["version"]
    assert app["ci"] == {**app["ci"], "enforcement": "full", "build_container": True}
    assert manifest["version"] == version
    assert quality["claim"].startswith("PiPhi-adapted executable evidence")
    assert quality["qualification"] == "unverified"
    for rule in quality["rules"].values():
        for evidence in rule.get("evidence", []):
            evidence_path = evidence.split("#", 1)[0]
            if evidence_path and not (ROOT / evidence_path).exists():
                raise AssertionError(f"missing quality evidence: {evidence}")
    print(json.dumps({"status": "valid", "version": version}, sort_keys=True))


if __name__ == "__main__":
    main()
