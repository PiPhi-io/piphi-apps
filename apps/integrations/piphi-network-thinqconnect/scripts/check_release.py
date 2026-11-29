#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(tag: str) -> None:
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise SystemExit("release tag must be vMAJOR.MINOR.PATCH")
    expected = tag.removeprefix("v")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    manifest = json.loads((ROOT / "src/manifest.json").read_text())
    app = json.loads((ROOT / "piphi-app.json").read_text())
    widget = json.loads((ROOT / "widgets/thinqconnect-overview/widget.manifest.json").read_text())
    versions = {
        pyproject["project"]["version"],
        manifest["version"],
        app["packages"][0]["version"],
        widget["version"],
        manifest["ui"]["widget_packages"][0]["version"],
    }
    if versions != {expected}:
        raise SystemExit(f"release version mismatch: {sorted(versions)} != {expected}")
    image = manifest["runtime"]["linux"]["container"]["image"]
    if image != f"ghcr.io/piphi-io/lg-thinq-connect:{expected}":
        raise SystemExit(f"unexpected release image: {image}")
    print(expected)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_release.py vMAJOR.MINOR.PATCH")
    main(sys.argv[1])
