import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from piphi_runtime_kit_python import ConfigSyncCoordinator, RuntimeConfigSnapshot, RuntimeProcessState

from piphi_android_adb_sidecar import lifecycle, state
from piphi_android_adb_sidecar.routes import config as routes
from piphi_android_adb_sidecar.routes import runtime as runtime_routes
from piphi_android_adb_sidecar.schemas import DeviceConfig
from piphi_android_adb_sidecar.transport import AdbSession


class SnapshotOrdering(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.coordinator = ConfigSyncCoordinator(RuntimeProcessState())
        self.entries = {}
        registry = Mock()
        registry.ids = lambda: list(self.entries)
        registry.get = self.entries.get
        registry.set = self.entries.__setitem__
        registry.remove = lambda key: self.entries.pop(key, None)
        registry.recent_events = []
        self.sessions = []
        self.enterContext(patch.multiple(
            state, controllers={}, _pending_cleanup={}, _lifecycle_lock=asyncio.Lock(),
            registry=registry, session_factory=self.session, append_runtime_event=Mock(),
        ))
        for module in (routes, lifecycle, state):
            self.enterContext(patch.object(module, "config_sync", self.coordinator))
        self.enterContext(patch.object(routes, "runtime", Mock()))
        self.enterContext(patch.object(state, "_removed_generation", None))
        self.config = DeviceConfig(id="tv", host="fake.local")

    async def test_state_reports_hidden_owner_until_retry_finishes(self):
        candidate = self.session(self.config)
        candidate.open.side_effect = OSError("private endpoint")
        candidate.close.side_effect = OSError("secret")
        with patch.object(state, "session_factory", return_value=candidate):
            with self.assertRaises(OSError):
                await state.apply_config(self.config)
        self.assertFalse(self.entries)
        response = AsyncMock(side_effect=lambda **kwargs: {"entries": []})
        with patch.object(state, "starter", SimpleNamespace(state=SimpleNamespace(response=response))):
            payload = await runtime_routes.state()
            self.assertEqual(payload["owned_config_ids"], ["tv"])
            self.assertEqual(payload["summary"]["active_config_count"], 1)
            self.assertNotIn("secret", str(payload))
            self.assertNotIn("fake.local", str(payload))
            gate = asyncio.Event()
            candidate.close.side_effect = gate.wait
            removal = asyncio.create_task(state.remove_config("tv"))
            await asyncio.sleep(0)
            reads = [asyncio.create_task(runtime_routes.state()) for _ in range(64)]
            await asyncio.sleep(0)
            blocked = all(not read.done() for read in reads)
            gate.set()
            self.assertTrue(await removal)
            results = await asyncio.gather(*reads)
            self.assertTrue(blocked)
            self.assertTrue(all(r["owned_config_ids"] == [] for r in results))

    def session(self, config):
        session = AdbSession(config, runner=AsyncMock())
        session.open = AsyncMock()
        session.close = AsyncMock()
        self.sessions.append(session)
        return session

    def snapshot(self, generation, *configs):
        return RuntimeConfigSnapshot(container_id="test", generation=generation, configs=list(configs))

    async def sync(self, snapshot):
        return await routes.sync_config(snapshot, SimpleNamespace(headers={}))

    async def startup(self, snapshot):
        async def rehydrate(**kwargs):
            await kwargs["apply_snapshot"](snapshot)

        with patch.object(lifecycle, "rehydrate_runtime_configs", rehydrate):
            await lifecycle.startup_sync(None, None)

    async def test_startup_and_http_serialize_through_generation_commit_and_ack(self):
        gate = asyncio.Event()
        first = self.session(self.config)
        first.open = gate.wait
        with patch.object(state, "session_factory", return_value=first):
            startup = asyncio.create_task(self.startup(self.snapshot(100, self.config)))
            await asyncio.sleep(0)
        stale = asyncio.gather(*(self.sync(self.snapshot(i)) for i in range(100)))
        latest = asyncio.create_task(self.sync(self.snapshot(101)))
        await asyncio.sleep(0)
        gate.set()
        await startup
        replies = await stale
        response = await latest
        self.assertTrue(all(r.status == "stale_ignored" and r.active_config_ids == ["tv"]
                            for r in replies))
        self.assertEqual(response.removed, ["tv"])
        self.assertEqual(self.coordinator.get_current_generation(), 101)
        self.assertFalse(state.controllers)

    async def test_empty_sync_retries_unregistered_candidate_before_ack(self):
        candidate = self.session(self.config)
        candidate.open.side_effect = OSError()
        candidate.close.side_effect = [OSError(), OSError(), None]
        with patch.object(state, "session_factory", return_value=candidate):
            with self.assertRaises(OSError):
                await state.apply_config(self.config)
        self.assertFalse(self.entries)
        with self.assertRaises(OSError):
            await self.startup(self.snapshot(7))
        self.assertIsNone(self.coordinator.get_current_generation())
        result = await self.sync(self.snapshot(7))
        self.assertEqual(result.removed, ["tv"])
        self.assertEqual(result.active_config_ids, [])
        self.assertEqual(candidate.close.await_count, 3)

    async def test_explicit_remove_fences_same_generation_until_newer_snapshot(self):
        snapshot = self.snapshot(11, self.config)
        await self.sync(snapshot)
        self.assertTrue(await state.remove_config("tv"))
        await self.startup(snapshot)
        responses = await asyncio.gather(*(self.sync(snapshot) for _ in range(64)))
        self.assertTrue(all(r.status == "stale_ignored" for r in responses))
        self.assertFalse(state.controllers)
        self.assertEqual(len(self.sessions), 1)
        self.assertEqual((await self.sync(self.snapshot(12, self.config))).status, "synced")
        self.assertIn("tv", state.controllers)

    async def test_effective_config_id_used_for_diff_and_reply(self):
        scoped = self.config.model_copy(update={"config_id": "scope:tv"})
        await self.sync(self.snapshot(3, scoped))
        first = self.sessions[0]
        result = await self.sync(self.snapshot(4, scoped))
        self.assertEqual(result.applied, ["scope:tv"])
        self.assertEqual(result.removed, [])
        self.assertEqual(self.sessions[-1].config.id, "tv")
        first.close.assert_not_awaited()
        with self.assertRaises(HTTPException) as error:
            await state.remove_config("tv")
        self.assertEqual(error.exception.status_code, 409)

    async def test_cancelled_sync_keeps_generation_and_retries_close(self):
        await self.sync(self.snapshot(1, self.config))
        self.sessions[0].close.side_effect = [asyncio.CancelledError(), None]
        with self.assertRaises(asyncio.CancelledError):
            await self.sync(self.snapshot(2))
        self.assertEqual(self.coordinator.get_current_generation(), 1)
        await self.startup(self.snapshot(2))
        self.assertEqual(self.sessions[0].close.await_count, 2)
        self.assertEqual(self.coordinator.get_current_generation(), 2)

    async def test_direct_remove_waits_for_snapshot_then_supersedes_queued_replays(self):
        gate = asyncio.Event()
        candidate = self.session(self.config)
        candidate.open = gate.wait
        snapshot = self.snapshot(25, self.config)
        with patch.object(state, "session_factory", return_value=candidate):
            applying = asyncio.create_task(self.sync(snapshot))
            await asyncio.sleep(0)
        removing = asyncio.create_task(state.remove_config("tv"))
        replays = asyncio.gather(*(self.sync(snapshot) for _ in range(128)))
        await asyncio.sleep(0)
        gate.set()
        self.assertEqual((await applying).active_config_ids, ["tv"])
        self.assertTrue(await removing)
        self.assertTrue(all(r.status == "stale_ignored" and not r.active_config_ids
                            for r in await replays))
        candidate.close.assert_awaited_once()

    async def test_empty_snapshot_supersedes_same_generation_even_after_failed_http_cleanup(self):
        await self.sync(self.snapshot(5, self.config))
        self.sessions[0].close.side_effect = [OSError("private"), None]
        empty = self.snapshot(6)
        with self.assertRaises(HTTPException) as error:
            await self.sync(empty)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(self.coordinator.get_current_generation(), 5)
        self.assertEqual((await self.sync(empty)).removed, ["tv"])
        await self.startup(self.snapshot(6, self.config))
        await self.startup(self.snapshot(None, self.config))
        self.assertFalse(state.controllers)
        self.assertEqual(self.coordinator.get_current_generation(), 6)
