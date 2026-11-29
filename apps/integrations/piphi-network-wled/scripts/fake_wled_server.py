#!/usr/bin/env python3
"""Minimal deterministic WLED JSON API used for exact-image qualification."""

from __future__ import annotations

import json
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

FIXTURES = Path("/fixtures")
DEVICE = json.loads((FIXTURES / "rgb.json").read_text(encoding="utf-8"))
PRESETS = json.loads((FIXTURES / "presets.json").read_text(encoding="utf-8"))


class Handler(BaseHTTPRequestHandler):
    def _write(self, value: Any, status: int = 200) -> None:
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        routes: dict[str, Any] = {
            "/json": DEVICE,
            "/json/si": {"state": DEVICE["state"], "info": DEVICE["info"]},
            "/json/effects": DEVICE["effects"],
            "/json/palettes": DEVICE["palettes"],
            "/presets.json": PRESETS,
        }
        if self.path in routes:
            self._write(deepcopy(routes[self.path]))
        else:
            self._write({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if self.path != "/json/state":
            self._write({"error": "not found"}, 404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        if "on" in payload:
            DEVICE["state"]["on"] = bool(payload["on"])
        if "bri" in payload:
            DEVICE["state"]["bri"] = int(payload["bri"])
        for requested in payload.get("seg", []):
            current = next(
                (item for item in DEVICE["state"]["seg"] if item["id"] == requested.get("id")),
                None,
            )
            if current is not None:
                current.update(requested)
        self._write({"success": True})

    def log_message(self, _format: str, *_args: Any) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 80), Handler).serve_forever()
