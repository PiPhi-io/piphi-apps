from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_quality_scale_is_evidence_backed_and_makes_no_ha_certification_claim() -> None:
    quality = json.loads((ROOT / "quality-scale.yaml").read_text())
    assert quality["certification_claim"] is False
    assert quality["marketplace_tier_unchanged"] == "bronze"
    assert len(quality["rules"]) == 54
    for rule, record in quality["rules"].items():
        assert record["status"] in {"done", "pending", "exempt"}, rule
        if record["status"] == "done":
            evidence = record.get("evidence")
            assert evidence, rule
            assert all((ROOT / path).exists() for path in evidence), rule
        else:
            assert record.get("comment"), rule
