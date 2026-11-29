from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def main() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    version = manifest["version"]
    expected_tag = os.getenv("RELEASE_TAG", f"v{version}")
    if expected_tag != f"v{version}":
        raise SystemExit(f"release tag {expected_tag} does not match v{version}")
    if not manifest["image"].endswith(f":{version}"):
        raise SystemExit("manifest image tag does not match version")
    artifacts = sorted((ROOT / "dist").glob("*"))
    if not artifacts:
        raise SystemExit("build dist artifacts first")
    checksums = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in artifacts)
    (ROOT / "dist" / "SHA256SUMS").write_text(checksums)
    print(checksums, end="")


if __name__ == "__main__":
    main()
