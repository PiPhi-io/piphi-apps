import os
import socket
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
os.environ.setdefault("PIPHI_ALLOW_UNAUTHENTICATED", "true")
TEST_STATE = tempfile.TemporaryDirectory(prefix="sonoff-lan-tests-", dir=ROOT / "data")
os.environ["PIPHI_AUTOMATION_LEDGER_PATH"] = str(
    Path(TEST_STATE.name) / "automation-actions.sqlite3"
)
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture(autouse=True)
def fake_network_only(monkeypatch: pytest.MonkeyPatch) -> None:
    def local_resolution(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    async def unavailable_transport(self, request):
        raise httpx.ConnectError("No live network access in tests", request=request)

    monkeypatch.setattr(socket, "getaddrinfo", local_resolution)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unavailable_transport)
