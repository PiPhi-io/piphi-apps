from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
manifest = json.loads((ROOT / "src/manifest.json").read_text())
behaviors = json.loads((ROOT / "src/behaviors.json").read_text())
quality = json.loads((ROOT / "quality-scale.yaml").read_text())
catalog = json.loads((ROOT / "capability-catalog.json").read_text())

if manifest["marketplace"]["quality_tier"] != quality["target_tier"]:
    raise SystemExit("manifest and package-local quality tier disagree")
if {item["runtime"]["command"] for item in behaviors["devices"][0]["actions"]} != set(manifest["commands"]):
    raise SystemExit("manifest and behavior commands disagree")
excluded_actions = {action for family in catalog["families"] if family["status"] != "implemented" for action in family["actions"]}
if excluded_actions & set(manifest["commands"]):
    raise SystemExit("excluded actions leaked into the release contract")
print("Aqara package contracts validated.")
