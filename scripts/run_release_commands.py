#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from app_tooling import ROOT, find_package, release_plan, run_release_commands


def widget_dispatch_plan(package_id: str, version: str, tag: str) -> dict[str, str]:
    plan = release_plan(package_id, version)
    _, _, package = find_package(package_id)
    if (
        package["type"] != "widget"
        or plan["artifact_kind"] != "widget"
        or tag != plan["tag"]
        or tag != f"apps/{package_id}/v{version}"
        or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.getenv("GITHUB_REF") != "refs/heads/main"
        or os.getenv("GITHUB_REF_NAME") != "main"
    ):
        raise SystemExit("widget dispatch requires the planned package tag and main workflow ref")
    sha = os.getenv("GITHUB_SHA", "")
    if not re.fullmatch("[0-9a-f]{40}", sha) or sha != subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip():
        raise SystemExit("widget checkout does not match workflow SHA")
    return plan


def validate_widget_source(source: Path, identity: dict, tag: str) -> None:
    """Revalidate in the signing process, including direct builder invocations."""
    if identity.get("publisher_id") != "io.piphi":
        raise SystemExit("unexpected widget publisher")
    plan = widget_dispatch_plan(f"io.piphi.{identity['package_id']}", identity["version"], tag)
    if source != ROOT / plan["app_path"] / plan["manifest"]:
        raise SystemExit("widget source does not match the selected release package")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--release-tag")
    args = parser.parse_args()
    if args.release_tag is None:
        run_release_commands(args.package, args.version)
        return
    plan = widget_dispatch_plan(args.package, args.version, args.release_tag)
    if json.loads(plan["release_commands"]) != ["pdm run python scripts/build_experience.py"]:
        parser.error("unsupported widget release command")
    subprocess.run(
        ["pdm", "run", "python", "scripts/build_experience.py", "--release-tag", plan["tag"]],
        cwd=ROOT / plan["app_path"], check=True,
    )


if __name__ == "__main__":
    main()
