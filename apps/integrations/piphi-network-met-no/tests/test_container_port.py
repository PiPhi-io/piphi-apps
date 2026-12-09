from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import uvicorn

from piphi_network_met_no.main import app, main

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("port", [None, "18091"])
def test_entrypoint_uses_selected_port(monkeypatch, port):
    monkeypatch.delenv("PORT", raising=False)
    if port is not None:
        monkeypatch.setenv("PORT", port)
    run = Mock()
    monkeypatch.setattr(uvicorn, "run", run)
    main()
    run.assert_called_once_with(
        app, host="0.0.0.0", port=int(port or "8090"), access_log=False,
    )


@pytest.mark.parametrize("port", [None, "18091"])
def test_image_healthcheck_uses_selected_port(monkeypatch, port):
    import io
    import urllib.request

    monkeypatch.delenv("PORT", raising=False)
    if port is not None:
        monkeypatch.setenv("PORT", port)
    urlopen = Mock(return_value=io.BytesIO(b'{"status":"ok"}'))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    dockerfile = (ROOT / "Dockerfile").read_text()
    line = next(line for line in dockerfile.splitlines() if line.startswith("HEALTHCHECK "))
    command = json.loads(line.split(" CMD ", 1)[1])
    exec(command[2], {})  # noqa: S102 -- Execute the trusted repository healthcheck, not input.
    urlopen.assert_called_once_with(
        f"http://127.0.0.1:{port or '8090'}/health", timeout=3,
    )
