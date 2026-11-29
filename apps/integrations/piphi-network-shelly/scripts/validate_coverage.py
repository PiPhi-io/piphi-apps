#!/usr/bin/env python3
"""Enforce package and critical-path line/branch coverage evidence."""

from __future__ import annotations

import json
from pathlib import Path

REPORT = Path(__file__).parents[1] / "coverage.json"
PACKAGE_COMBINED_MIN = 90.0
PACKAGE_BRANCH_MIN = 85.0
CRITICAL_COMBINED_MIN = 90.0
CRITICAL_BRANCH_MIN = 85.0
CRITICAL_FILES = (
    "src/piphi_network_shelly/shelly_client.py",
    "src/piphi_network_shelly/state.py",
)


def require(label: str, actual: float, minimum: float) -> None:
    if actual < minimum:
        raise SystemExit(f"{label} coverage {actual:.2f}% is below {minimum:.2f}%")


def branch_percent(summary: dict[str, int | float]) -> float:
    total = int(summary["num_branches"])
    covered = int(summary["covered_branches"])
    return 100.0 if total == 0 else covered * 100.0 / total


def main() -> None:
    report = json.loads(REPORT.read_text())
    totals = report["totals"]
    require("package combined", float(totals["percent_covered"]), PACKAGE_COMBINED_MIN)
    require("package branch", branch_percent(totals), PACKAGE_BRANCH_MIN)
    for filename in CRITICAL_FILES:
        summary = report["files"][filename]["summary"]
        require(
            f"{filename} combined",
            float(summary["percent_covered"]),
            CRITICAL_COMBINED_MIN,
        )
        require(f"{filename} branch", branch_percent(summary), CRITICAL_BRANCH_MIN)


if __name__ == "__main__":
    main()
