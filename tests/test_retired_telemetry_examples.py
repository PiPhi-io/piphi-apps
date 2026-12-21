"""Exercise only the integration routers, without loading any device runtime."""

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

INTEGRATIONS = Path(__file__).resolve().parents[1] / "apps" / "integrations"
APPS = ("plex", "waste-collection", "pfsense", "reolink", "android-tv", "mikrotik-router", "wled", "zwave")


@unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"),
                     "requires integration FastAPI and HTTPX dependencies")
class RetiredTelemetryExamples(unittest.IsolatedAsyncioTestCase):
    async def test_examples_are_gone_without_runtime_calls(self):
        import httpx
        from fastapi import FastAPI

        for slug in APPS:
            name = f"piphi-network-{slug}"
            path = INTEGRATIONS / name / "src" / name.replace("-", "_") / "routes" / "telemetry.py"
            spec = importlib.util.spec_from_file_location("isolated.routes.telemetry", path)
            module = importlib.util.module_from_spec(spec)
            state, kit = Mock(), Mock()
            entry = {"config_id": "test", "device_id": "device"}
            state.registry.primary_entry.return_value = state.get_entry_or_404.return_value = entry
            with patch.dict(sys.modules, {
                "isolated.state": state,
                "piphi_runtime_kit_python": kit,
                "piphi_runtime_kit_python.fastapi": kit.fastapi,
            }):
                spec.loader.exec_module(module)
            app = FastAPI()
            app.include_router(module.router)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for route in ("/telemetry/example", "/telemetry/device/test/example"):
                    with self.subTest(app=slug, route=route):
                        state.reset_mock()
                        kit.reset_mock()
                        response = await client.post(route)
                        self.assertEqual(response.status_code, 410, (response.json(), kit.mock_calls))
                        self.assertIs(response.json()["ok"], False)
                        self.assertEqual(state.mock_calls, [])
                        self.assertEqual(kit.mock_calls, [])
