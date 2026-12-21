#!/usr/bin/env python3
"""Create a reviewable registry cutover proposal from release evidence."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from zipfile import BadZipFile

from app_tooling import ROOT, find_package, release_plan


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--widget-dir", type=Path)
    parser.add_argument("--output", default="registry-proposal.json")
    args = parser.parse_args()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
        parser.error("--digest must be sha256: followed by 64 lowercase hex digits")

    path, _app, package = find_package(args.package)
    plan = release_plan(args.package, args.version)
    repository = os.environ.get("GITHUB_REPOSITORY", "PiPhi-io/piphi-apps")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    proposal = {
        "schema_version": 1,
        "id": args.package,
        "kind": package["type"],
        "version": args.version,
        "repo_name": "piphi-apps",
        "repo_url": f"{server}/{repository}",
        "manifest_path": (path.relative_to(ROOT) / package["manifest"]).as_posix(),
        "ref": plan["tag"],
    }
    if package["type"] == "widget" or plan["artifact_kind"] == "widget":
        if package["type"] != "widget" or plan["artifact_kind"] != "widget":
            parser.error("widget package and artifact kinds must agree")
        if args.widget_dir is None:
            parser.error("--widget-dir is required for signed widget evidence")
        from widget_release import widget_artifact

        try:
            proposal["artifact"] = widget_artifact(
                args.widget_dir, path / package["manifest"], package, args.digest
            )
        except (ValueError, OSError, BadZipFile) as exc:
            parser.error(str(exc))
    elif plan["artifact_kind"] == "oci":
        proposal["image"] = f"{plan['image']}:{args.version}"
        proposal["digest"] = args.digest
    else:
        proposal["artifact"] = {
            "release_asset": f"{args.package}-{args.version}.tgz",
            "integrity": args.digest,
        }
    Path(args.output).write_text(json.dumps(proposal, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
