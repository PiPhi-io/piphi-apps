from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE_REPOSITORY = "ghcr.io/piphi-io/piphi-network-waste-collection"
TAG_PATTERN = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")


def main() -> int:
    if len(sys.argv) != 2 or TAG_PATTERN.fullmatch(sys.argv[1].strip()) is None:
        raise SystemExit("usage: check_release.py v<semantic-version>")
    release_ref = sys.argv[1].strip()
    version = release_ref.removeprefix("v")
    manifest = json.loads((ROOT / "manifest.json").read_text())
    with (ROOT / "pyproject.toml").open("rb") as handle:
        project_version = tomllib.load(handle)["project"]["version"]
    settings = (ROOT / "src/piphi_network_waste_collection/settings.py").read_text()
    runtime_version = re.search(r'^INTEGRATION_VERSION = "([^"]+)"$', settings, re.MULTILINE)
    expected_image = f"{IMAGE_REPOSITORY}:{version}"
    actual = [manifest["version"], project_version, runtime_version.group(1) if runtime_version else None,
              manifest["image"], manifest["runtime"]["linux"]["container"]["image"]]
    expected = [version, version, version, expected_image, expected_image]
    if actual != expected:
        raise SystemExit(f"release metadata mismatch: expected {expected!r}, got {actual!r}")
    print(f"Release metadata is synchronized for {release_ref}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
