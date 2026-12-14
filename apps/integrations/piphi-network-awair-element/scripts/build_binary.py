from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "scripts" / "binary_entry.py"
MANIFEST = ROOT / "src" / "manifest.json"
BASE_NAME = "awair-element-local-api"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a native executable with PyInstaller.")
    parser.add_argument("--clean", action="store_true", help="remove PyInstaller build directories before building")
    parser.add_argument("--name", default=default_binary_name(), help="output executable name")
    args = parser.parse_args()

    if args.clean:
        shutil.rmtree(ROOT / "build" / "pyinstaller", ignore_errors=True)
        shutil.rmtree(ROOT / "dist" / "binary", ignore_errors=True)

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        "--onefile",
        "--paths",
        str(ROOT / "src"),
        "--add-data",
        f"{MANIFEST}:com_piphi_await_element",
        "--add-data",
        f"{ROOT / 'src' / 'behaviors.json'}:com_piphi_await_element",
        "--collect-all",
        "piphi_runtime_kit_python",
        "--collect-all",
        "zeroconf",
        "--name",
        args.name,
        "--distpath",
        str(ROOT / "dist" / "binary"),
        "--workpath",
        str(ROOT / "build" / "pyinstaller"),
        "--specpath",
        str(ROOT / "build" / "pyinstaller"),
        "--collect-submodules",
        "uvicorn",
        "--collect-submodules",
        "httptools",
        "--collect-submodules",
        "watchfiles",
        "--collect-submodules",
        "websockets",
        "--hidden-import",
        "com_piphi_await_element.app",
    ]
    if platform.system() == "Windows":
        with tempfile.TemporaryDirectory(prefix="awair-version-") as temporary:
            version_file = Path(temporary) / "version.txt"
            manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
            version_file.write_text(
                windows_version_resource(manifest["name"], manifest["version"]),
                encoding="utf-8",
            )
            subprocess.run(
                [*command, "--version-file", str(version_file), str(ENTRYPOINT)],
                cwd=ROOT,
                check=True,
            )
    else:
        subprocess.run([*command, str(ENTRYPOINT)], cwd=ROOT, check=True)


def windows_version_resource(product_name: str, version: str) -> str:
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:[-+][0-9A-Za-z.+-]+)?", version)
    if not product_name.strip() or not match:
        raise ValueError("Windows executable requires a product name and a three-part version")
    components = tuple(int(component) for component in match.groups())
    if any(component > 65535 for component in components):
        raise ValueError("Windows version components must fit in 16 bits")
    fixed_version = (*components, 0)
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={fixed_version}, prodvers={fixed_version},
    mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904b0', [
      StringStruct('FileDescription', {product_name!r}),
      StringStruct('FileVersion', {version!r}),
      StringStruct('ProductName', {product_name!r}),
      StringStruct('ProductVersion', {version!r}),
    ])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])]),
  ],
)
"""


def default_binary_name() -> str:
    system = platform.system().lower() or "unknown"
    machine = normalize_machine(platform.machine())
    suffix = ".exe" if system == "windows" else ".bin"
    return f"{BASE_NAME}-{system}-{machine}{suffix}"


def normalize_machine(machine: str) -> str:
    normalized = machine.lower().replace("amd64", "x86_64")
    if normalized in {"arm64", "aarch64"}:
        return "arm64"
    return normalized or "unknown"


if __name__ == "__main__":
    main()
