from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_shared_six_category_score_is_evidenced_without_governance_promotion() -> None:
    score = json.loads((ROOT / "quality-score.json").read_text())
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert len(score["categories"]) == 6
    average = sum(category["rating"] for category in score["categories"].values()) / 6
    assert score["score"] == round(average * 20)
    assert score["maximum"] == 100
    assert score["score"] >= 90
    assert score["marketplace_quality_tier"] == manifest["marketplace"]["quality_tier"] == "unrated"
    assert score["qualification_status"] == manifest["marketplace"]["governance"]["qualification"]["status"] == "unverified"
    assert score["physical_qualification_claim"] is False
    assert (ROOT / score["rubric_source"].split("#", 1)[0]).exists()
    for category in score["categories"].values():
        assert 0 <= category["rating"] <= category["maximum"] == 5
        for evidence in category["evidence"]:
            assert (ROOT / evidence).exists(), evidence
