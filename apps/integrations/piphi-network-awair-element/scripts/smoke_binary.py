"""Exercise the real executable without an Awair device or a running Core."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    candidates = sorted((ROOT / "dist" / "binary").glob("*.exe"))
    binary = args.binary or (candidates[0] if len(candidates) == 1 else None)
    if binary is None:
        parser.error("pass --binary or build exactly one Windows executable")
    binary = binary.resolve(strict=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    token = secrets.token_urlsafe(32)
    opener = build_opener(ProxyHandler({}))
    with tempfile.TemporaryDirectory(prefix="awair-native-smoke-") as temporary:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env.pop("PIPHI_ALLOW_UNAUTHENTICATED", None)
        env.update(
            PORT=str(port),
            PIPHI_INTEGRATION_INTERNAL_TOKEN=token,
            PIPHI_CONTAINER_ID="awair-native-smoke",
            PIPHI_CORE_BASE_URL="http://127.0.0.1:1",
            PIPHI_AUTOMATION_LEDGER_PATH=str(Path(temporary) / "ledger.sqlite3"),
            PIPHI_CONFIG_SNAPSHOT_PATH=str(Path(temporary) / "configs.json"),
        )
        # An unrelated cwd proves resources are bundled, not read from the source tree.
        with (Path(temporary) / "worker.log").open("w+", encoding="utf-8") as log:
            process = subprocess.Popen(
                [str(binary)], cwd=temporary, env=env, stdout=log, stderr=log,
            )
            try:
                base = f"http://127.0.0.1:{port}"
                deadline = time.monotonic() + 60
                while True:
                    if process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(f"worker exited during startup:\n{log.read()}")
                    try:
                        with opener.open(base + "/health", timeout=2) as response:
                            health = json.load(response)
                        if not isinstance(health, dict):
                            raise TypeError("health must be a JSON object")
                        break
                    except (URLError, TimeoutError):
                        if time.monotonic() >= deadline:
                            log.seek(0)
                            raise RuntimeError(f"health readiness timed out:\n{log.read()}")
                        time.sleep(0.2)

                try:
                    opener.open(base + "/diagnostics", timeout=5)
                except HTTPError as exc:
                    if exc.code != 401:
                        raise AssertionError(f"expected 401, got {exc.code}") from exc
                else:
                    raise AssertionError("protected route accepted an unauthenticated request")
                request = Request(
                    base + "/manifest.json", headers={"X-PiPhi-Integration-Token": token},
                )
                with opener.open(request, timeout=5) as response:
                    manifest = json.load(response)
                if manifest["id"] != "awair-element-local-api":
                    raise AssertionError("wrong bundled integration manifest")
                request = Request(
                    base + "/diagnostics", headers={"X-PiPhi-Integration-Token": token},
                )
                with opener.open(request, timeout=5) as response:
                    if not isinstance(json.load(response), dict):
                        raise TypeError("diagnostics must be a JSON object")
                print("PASS: executable health, bundled manifest, auth rejection and authenticated diagnostics")
                print("NOT QUALIFIED: physical Awair, mDNS, signing and Chief lifecycle")
            finally:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        capture_output=True, check=False,
                    )
                elif process.poll() is None:
                    process.terminate()
                process.wait(timeout=15)


if __name__ == "__main__":
    main()
