from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
manifest = json.loads((ROOT / "src" / "manifest.json").read_text(encoding="utf-8"))
behaviors = json.loads((ROOT / "src" / "behaviors.json").read_text(encoding="utf-8"))
quality = json.loads((ROOT / "quality-scale.yaml").read_text(encoding="utf-8"))
catalog = json.loads((ROOT / "capability-catalog.json").read_text(encoding="utf-8"))

required = {"health", "entities", "command", "config", "ui_config"}
missing = required - set(manifest.get("api", {}).get("endpoints", {}))
if missing:
    raise SystemExit(f"manifest missing endpoints: {sorted(missing)}")
if not behaviors.get("devices"):
    raise SystemExit("behaviors.json must declare at least one device")
if manifest.get("runtime", {}).get("linux", {}).get("container", {}).get("ports", [{}])[0].get("container") != 3090:
    raise SystemExit("manifest container port must remain 3090")
if manifest.get("marketplace", {}).get("quality_tier") != quality.get("target_tier"):
    raise SystemExit("manifest and package-local quality tier disagree")
implemented_actions = {
    item["id"] for item in catalog.get("capabilities", [])
    if item.get("status") == "implemented" and item.get("kind") == "action"
}
if implemented_actions != set(manifest.get("commands", {})):
    raise SystemExit("capability catalog actions and manifest commands disagree")
schema_text = json.dumps(manifest.get("config", {}).get("schema", {})).lower()
if "access_token" in schema_text or '"vin"' in schema_text:
    raise SystemExit("raw tokens and VINs must not be user configuration fields")

print("Tesla runtime contract files are valid")
