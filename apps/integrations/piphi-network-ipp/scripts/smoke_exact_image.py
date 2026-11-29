#!/usr/bin/env python3
"""Smoke an immutable released image for auth, read-only, and restart behavior."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from pyipp.enums import IppTag
from pyipp.serializer import construct_attribute


EXACT_IMAGE = re.compile(r"^[^@\s]+/[^@\s]+@sha256:[0-9a-f]{64}$")
FIXTURE_BASE = "python:3.14.2-slim@sha256:1a3c6dbfd2173971abba880c3cc2ec4643690901f6ad6742d0827bae6cefc925"


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True, capture_output=True)


def request(port: int, path: str, token: str | None = None, payload: Any = None) -> tuple[int, Any]:
    headers = {}
    if token is not None:
        headers["X-PiPhi-Integration-Token"] = token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
    try:
        with urlopen(req, timeout=3) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except HTTPError as exc:
        raw = exc.read()
        return exc.code, json.loads(raw) if raw else None


def wait_health(container: str) -> int:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        mapping = run("docker", "port", container, "8090/tcp", check=False).stdout.strip()
        if mapping:
            port = int(mapping.rsplit(":", 1)[1])
            try:
                if request(port, "/health")[0] == 200:
                    return port
            except (OSError, ValueError):
                pass
        time.sleep(0.5)
    raise RuntimeError(f"{container} did not become healthy")


def ipp_response() -> bytes:
    encoded = struct.pack(">bbhi", 2, 0, 0, 1)
    encoded += struct.pack(">b", IppTag.OPERATION.value)
    encoded += construct_attribute("attributes-charset", "utf-8", IppTag.CHARSET)
    encoded += construct_attribute("attributes-natural-language", "en", IppTag.LANGUAGE)
    encoded += struct.pack(">b", IppTag.PRINTER.value)
    for name, value, tag in (
        ("printer-uuid", "urn:uuid:cfe92100-67c4-11d4-a45f-f8d027761251", IppTag.URI),
        ("printer-state", 3, IppTag.ENUM),
        ("printer-state-reasons", "none", IppTag.KEYWORD),
        ("printer-name", "Exact Image Fixture", IppTag.NAME),
        ("printer-make-and-model", "PiPhi Fixture", IppTag.TEXT),
        ("printer-device-id", "MFG:PIPHI;MDL:Fixture;SN:EXACT-001;", IppTag.TEXT),
        ("printer-uri-supported", "ipp://fixture:631/ipp/print", IppTag.URI),
        ("printer-pages-completed", 42, IppTag.INTEGER),
    ):
        encoded += construct_attribute(name, value, tag)
    return encoded + struct.pack(">b", IppTag.END.value)


def start_app(name: str, image: str, network: str, volume: str, token: str) -> int:
    run(
        "docker", "run", "-d", "--name", name, "--network", network,
        "--read-only", "--cap-drop", "ALL", "--tmpfs", "/tmp",
        "-p", "127.0.0.1::8090",
        "-e", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={token}",
        "-e", "PORT=8090",
        "--mount", f"type=volume,source={volume},target=/var/lib/piphi/ipp",
        image,
    )
    return wait_health(name)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True, help="OCI reference pinned with @sha256")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not EXACT_IMAGE.fullmatch(args.image):
        parser.error("--image must be an immutable registry/repository@sha256 reference")

    nonce = f"ipp-smoke-{os.getpid()}"
    network, volume = f"{nonce}-net", f"{nonce}-data"
    fixture, app = f"{nonce}-fixture", f"{nonce}-app"
    token = "exact-image-smoke-token"
    evidence: dict[str, Any] = {"image": args.image, "checks": {}}
    with tempfile.TemporaryDirectory(prefix="piphi-ipp-smoke-") as temporary:
        root = Path(temporary)
        (root / "response.bin").write_bytes(ipp_response())
        (root / "server.py").write_text(
            "from http.server import BaseHTTPRequestHandler,HTTPServer\n"
            "BODY=open('/fixture/response.bin','rb').read()\n"
            "class H(BaseHTTPRequestHandler):\n"
            " def do_POST(self):\n"
            "  self.rfile.read(int(self.headers.get('Content-Length','0')))\n"
            "  self.send_response(200);self.send_header('Content-Type','application/ipp');self.send_header('Content-Length',str(len(BODY)));self.end_headers();self.wfile.write(BODY)\n"
            " def log_message(self,*args): pass\n"
            "HTTPServer(('0.0.0.0',631),H).serve_forever()\n"
        )
        root.chmod(0o755)
        (root / "server.py").chmod(0o644)
        (root / "response.bin").chmod(0o644)
        try:
            run("docker", "pull", args.image)
            run("docker", "network", "create", network)
            run("docker", "volume", "create", volume)
            run(
                "docker", "run", "-d", "--name", fixture, "--network", network,
                "--network-alias", "fixture", "--read-only", "--cap-drop", "ALL",
                "--mount", f"type=bind,source={root},target=/fixture,readonly",
                FIXTURE_BASE, "python", "/fixture/server.py",
            )
            port = start_app(app, args.image, network, volume, token)
            evidence["checks"]["auth_missing"] = request(port, "/entities")[0] == 401
            evidence["checks"]["auth_invalid"] = request(port, "/entities", "wrong")[0] == 401
            evidence["checks"]["auth_valid"] = request(port, "/entities", token)[0] == 200
            deadline = time.monotonic() + 20
            status, configured = 0, None
            while time.monotonic() < deadline:
                status, configured = request(
                    port,
                    "/config",
                    token,
                    {"id": "exact-image", "uri": "ipp://fixture:631/ipp/print"},
                )
                if status == 200:
                    break
                time.sleep(0.5)
            evidence["checks"]["configured"] = status == 200 and configured["status"] == "configured"
            if not evidence["checks"]["configured"]:
                raise RuntimeError(f"fixture configuration failed: {status} {configured}")
            inspect = json.loads(run("docker", "inspect", app).stdout)[0]
            evidence["checks"]["read_only_declared"] = inspect["HostConfig"]["ReadonlyRootfs"] is True
            evidence["checks"]["root_write_denied"] = run(
                "docker", "exec", app, "sh", "-c", "touch /app/forbidden",
                check=False,
            ).returncode != 0

            run("docker", "rm", "-f", app)
            port = start_app(app, args.image, network, volume, token)
            status, restored = request(port, "/state", token)
            restored_state = restored["entries"]["exact-image"]["latest_state"]
            evidence["checks"]["restart_restored_stale"] = (
                status == 200
                and restored_state["available"] is False
                and restored_state["stale"] is True
            )
            evidence["passed"] = all(evidence["checks"].values())
            rendered = json.dumps(evidence, indent=2, sort_keys=True)
            if args.output:
                args.output.write_text(rendered + "\n")
            print(rendered)
            return 0 if evidence["passed"] else 1
        except Exception:
            for container in (fixture, app):
                logs = run("docker", "logs", container, check=False)
                print(f"[{container} logs]\n{logs.stdout}{logs.stderr}")
            raise
        finally:
            run("docker", "rm", "-f", app, fixture, check=False)
            run("docker", "network", "rm", network, check=False)
            run("docker", "volume", "rm", volume, check=False)


if __name__ == "__main__":
    raise SystemExit(main())
