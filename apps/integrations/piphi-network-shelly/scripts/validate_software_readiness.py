#!/usr/bin/env python3
"""Recompute Shelly's package-local score from the canonical shared rubric."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parents[1]
REPOSITORY = ROOT.parents[2]


def main() -> None:
    rubric = json.loads((REPOSITORY / "docs/software-readiness-rubric.json").read_text())
    score = json.loads((ROOT / "software-readiness.json").read_text())
    manifest = json.loads((ROOT / "manifest.json").read_text())
    expected = {
        criterion["id"]: criterion["points"]
        for category in rubric["categories"]
        for criterion in category["criteria"]
    }
    rows = score["criteria"]
    if score["rubric_id"] != rubric["id"] or score["rubric_path"] != "docs/software-readiness-rubric.json":
        raise SystemExit("software readiness does not identify the canonical rubric")
    if len(rows) != len(expected) or {row["id"] for row in rows} != set(expected):
        raise SystemExit("software readiness must contain every rubric criterion exactly once")
    awarded = 0
    for row in rows:
        points = int(row["points"])
        canonical = int(expected[row["id"]])
        if row["status"] == "awarded":
            if points != canonical or not row["evidence"]:
                raise SystemExit(f"invalid awarded criterion: {row['id']}")
            awarded += points
        elif row["status"] == "not_awarded":
            if points != 0 or not row.get("limitation"):
                raise SystemExit(f"invalid unawarded criterion: {row['id']}")
        else:
            raise SystemExit(f"invalid criterion status: {row['id']}")
    if awarded != score["claimed_score"]:
        raise SystemExit(f"claimed score {score['claimed_score']} does not recompute to {awarded}")
    if score["package_version"] != manifest["version"]:
        raise SystemExit("software readiness version does not match manifest")
    governance = manifest["marketplace"]["governance"]
    if (
        manifest["marketplace"]["quality_tier"] != "unrated"
        or governance["publication_status"] != "draft"
        or governance["rollout_percent"] != 0
        or governance["qualification"] != {"status": "unverified"}
        or score["qualification"]["physical_live"] != "unverified"
    ):
        raise SystemExit("software evidence must preserve unrated/draft/0/unverified governance")
    print(f"Shelly software readiness score: {awarded}/{rubric['total_points']}")


if __name__ == "__main__":
    main()
