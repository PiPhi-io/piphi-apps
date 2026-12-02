"""Build an UNSIGNED development executable; never publish or weaken admission."""
import argparse
import hashlib
import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This development build currently targets native Windows only")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    sources = [
        *sorted((ROOT / "src").rglob("*.py")),
        ROOT / "scripts/binary_entry.py", Path(__file__),
        ROOT / "manifest.json", ROOT / "pyproject.toml", ROOT / "piphi-app.json",
    ]
    hashes = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", "waste-collection-native-pilot-unsigned",
        "--paths", str(ROOT / "src"),
        "--collect-all", "piphi_runtime_kit_python",
        "--collect-all", "tzdata",
        "--collect-submodules", "uvicorn",
        "--distpath", str(output),
        "--workpath", str(output / "build"),
        "--specpath", str(output / "spec"),
        str(ROOT / "scripts/binary_entry.py"),
    ], check=True, cwd=ROOT)
    if hashes != {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}:
        raise RuntimeError("Build inputs changed; do not qualify this executable")
    binary = output / "waste-collection-native-pilot-unsigned.exe"
    (output / "native-build-info.json").write_text(json.dumps({
        "unsigned_development_only": True,
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "source_files": hashes,
        "python": sys.version,
        "build_environment": sorted(
            [{"name": dist.metadata["Name"], "version": dist.version} for dist in importlib.metadata.distributions()],
            key=lambda item: item["name"].lower(),
        ),
        "release_locked_or_complete_sbom": False,
    }, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
