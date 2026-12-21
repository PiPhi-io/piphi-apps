"""Fresh interpreter, synthetic Core and unavailable sidecar; no listeners."""

import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from piphi_network_android_tv import lifecycle, state
from piphi_network_android_tv.app import create_app


async def main():
    calls = []
    device = {"id": "tv", "host": "192.0.2.30", "transport": "adb", "enable_controls": True}

    def peer(request):
        calls.append(request.url.path)
        return httpx.Response(503)

    def core(_request):
        return httpx.Response(200, json=[{
            "config_id": "tv", "config_data": device, "runtime_delivery": {"desired_generation": 8},
        }])

    headers = {"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "test-token"}
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(peer), base_url="http://side") as side,
        httpx.AsyncClient(transport=httpx.MockTransport(core)) as upstream,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), headers=headers, base_url="http://parent",
        ) as parent,
    ):
        adb = state.android_tv_service.adb
        await adb._client.aclose()
        adb._client = side
        adb._enforce_network_policy = False
        await lifecycle.startup_sync(state.runtime, upstream)
        assert not state.registry.ids() and not calls
        assert (await parent.post("/config", json=device)).status_code == 503
        assert (await parent.post("/deconfigure/tv")).status_code == 503
        assert calls == ["/deconfigure"]


if __name__ == "__main__":
    asyncio.run(main())
