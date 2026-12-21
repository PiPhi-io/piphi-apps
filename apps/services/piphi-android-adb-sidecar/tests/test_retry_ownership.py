import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from piphi_android_adb_sidecar import state
from piphi_android_adb_sidecar.parent_contract_v1 import PropertyQuery, ReadableProperty
from piphi_android_adb_sidecar.routes import config as routes
from piphi_android_adb_sidecar.transport import (
    AdbOfflineError,
    AdbSession,
    AdbTransportError,
    CommandResult,
)


class RetryOwnership(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entries = {}
        registry = Mock()
        registry.get = self.entries.get
        registry.ids = lambda: list(self.entries)
        registry.set = self.entries.__setitem__
        registry.remove = lambda key: self.entries.pop(key, None)
        self.sessions = []
        self.enterContext(patch.multiple(
            state, controllers={}, registry=registry, session_factory=self.session,
            append_runtime_event=Mock(), make_entry=lambda c: {"config_id": c.id, "device_id": c.id},
        ))
        for name, value in (("_lifecycle_lock", asyncio.Lock()), ("_pending_cleanup", {})):
            self.enterContext(patch.object(state, name, value, create=True))
        self.config = SimpleNamespace(id="tv", host="fake", port=5555, alias=None,
                                      queue_capacity=100, connect_timeout_ms=500)

    def session(self, config):
        session = AdbSession(config, runner=AsyncMock())
        session.runner.run.return_value = CommandResult(0, "disconnected", "")
        session.open = AsyncMock()
        session.target_id = "lease"
        self.sessions.append(session)
        return session

    async def test_disconnect_requires_success(self):
        session = self.session(self.config)
        for result in (CommandResult(1, "", "failed"), CommandResult(0, "", "", True),
                       CommandResult(0, "failed to disconnect", ""), OSError(), AdbOfflineError()):
            with self.subTest(result=result):
                session.runner.run.side_effect = [result]
                with self.assertRaises((AdbTransportError, OSError)):
                    await session.close()

    async def test_disconnect_checks_status_not_endpoint_text(self):
        self.config.host = "failed-tv.local"
        session = self.session(self.config)
        session.runner.run.return_value = CommandResult(0, "disconnected failed-tv.local:5555", "")
        await session.close()

    async def test_failed_remove_retries_same_owner_and_blocks_stale_control(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        old.session.close = AsyncMock(side_effect=[OSError(), None])
        with self.assertRaises(OSError):
            await state.remove_config("tv")
        self.assertIs(state.controllers.get("tv"), old)
        self.assertIn("tv", self.entries)
        self.assertIsNone(state.get_controller_by_target("lease"))
        with self.assertRaises(AdbOfflineError):
            await old.reconnect()
        with self.assertRaises(AdbOfflineError):
            await old.execute(SimpleNamespace())
        self.assertTrue(await state.remove_config("tv"))
        self.assertEqual(old.session.close.await_count, 2)
        self.assertFalse(await state.remove_config("tv"))

    async def test_cancelled_shutdown_keeps_retry_owner(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        old.session.close = AsyncMock(side_effect=[asyncio.CancelledError(), None])
        with self.assertRaises(asyncio.CancelledError):
            await state.shutdown_controllers()
        await state.shutdown_controllers()
        self.assertEqual(old.session.close.await_count, 2)

    async def test_cancelled_remove_while_draining_rejects_new_work_and_waits_on_retry(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        gate = asyncio.Event()

        async def wait_for_result(properties, *, timeout_ms):
            await gate.wait()
            return {}

        old.session.query_properties = wait_for_result
        request = SimpleNamespace(
            target=SimpleNamespace(target_id="lease"), timeout_ms=500,
            command=PropertyQuery(operation="property_query", properties=[ReadableProperty.PRODUCT_MODEL]),
        )
        work = asyncio.create_task(old.execute(request))
        await asyncio.sleep(0)
        removal = asyncio.create_task(state.remove_config("tv"))
        await asyncio.sleep(0)
        removal.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await removal
        with self.assertRaises(AdbOfflineError):
            await old.execute(None)
        retry = asyncio.create_task(state.remove_config("tv"))
        await asyncio.sleep(0)
        old.session.runner.run.assert_not_awaited()
        gate.set()
        await work
        self.assertTrue(await retry)

    async def test_both_routes_report_retryable_disconnect_failure(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        old.session.close = AsyncMock(side_effect=OSError("private endpoint"))
        for route, arg in ((routes.deconfigure, {"config_id": "tv"}), (routes.deconfigure_by_path, "tv")):
            with self.assertRaises(HTTPException) as error:
                await route(arg)
            self.assertEqual(error.exception.status_code, 503)
            self.assertNotIn("private", error.exception.detail)

    async def test_parallel_apply_cannot_claim_a_second_id_or_overtake_remove(self):
        gate = asyncio.Event()
        first = self.session(self.config)
        first.open = gate.wait
        with patch.object(state, "session_factory", return_value=first):
            applying = asyncio.create_task(state.apply_config(self.config))
            await asyncio.sleep(0)
        others = [SimpleNamespace(**(vars(self.config) | {"id": str(i)})) for i in range(64)]
        attempts = asyncio.gather(*(state.apply_config(c) for c in others), return_exceptions=True)
        removal = asyncio.create_task(state.remove_config("tv"))
        await asyncio.sleep(0)
        gate.set()
        await applying
        self.assertTrue(all(isinstance(result, ValueError) for result in await attempts))
        self.assertTrue(await removal)
        self.assertFalse(state.controllers)

    async def test_failed_shared_candidate_does_not_disconnect_previous(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        candidate = self.session(self.config)
        candidate.open.side_effect = AdbOfflineError()
        with patch.object(state, "session_factory", return_value=candidate):
            with self.assertRaises(ValueError):
                await state.apply_config(self.config)
        self.assertIs(state.get_controller_by_target("lease"), old)
        candidate.runner.run.assert_not_awaited()

    async def test_invalid_endpoint_does_not_issue_disconnect(self):
        with patch("piphi_android_adb_sidecar.transport.require_local_endpoint",
                   new=AsyncMock(side_effect=ValueError())):
            session = AdbSession(self.config, runner=AsyncMock())
            with patch.object(state, "session_factory", return_value=session):
                with self.assertRaises(ValueError):
                    await state.apply_config(self.config)
            session.runner.run.assert_not_awaited()

    async def test_scoped_or_unknown_id_cannot_confirm_absence_or_remove_raw(self):
        await state.apply_config(self.config)
        for key in ("scope:tv", "sibling"):
            with self.assertRaises(HTTPException) as error:
                await state.remove_config(key)
            self.assertEqual(error.exception.status_code, 409)
        self.assertIn("tv", self.entries)
        self.sessions[0].runner.run.assert_not_awaited()

    async def test_replacement_waits_for_queue_and_concurrent_removers_close_once(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        gate = asyncio.Event()
        work = asyncio.create_task(old.session.queue.submit(gate.wait))
        await asyncio.sleep(0)
        replacement = asyncio.create_task(state.apply_config(self.config))
        await asyncio.sleep(0)
        blocked = not replacement.done() and not any(s.open.await_count for s in self.sessions[1:])
        gate.set()
        await asyncio.gather(work, replacement)
        self.assertTrue(blocked)
        old.session.runner.run.assert_not_awaited()
        with self.assertRaises(AdbOfflineError):
            await old.reconnect()
        results = await asyncio.gather(*(state.remove_config("tv") for _ in range(128)))
        self.assertEqual(sum(results), 1)
        self.sessions[-1].runner.run.assert_awaited_once()

    async def test_both_failed_disconnects_remain_retryable_during_endpoint_change(self):
        await state.apply_config(self.config)
        old = state.get_controller()
        old.session.close = AsyncMock(side_effect=[OSError(), None])
        other = SimpleNamespace(**(vars(self.config) | {"host": "new"}))
        candidate = self.session(other)
        candidate.close = AsyncMock(side_effect=[OSError(), None])
        with patch.object(state, "session_factory", return_value=candidate):
            with self.assertRaises(OSError):
                await state.apply_config(other)
        self.assertTrue(await state.remove_config("tv"))
        self.assertEqual((old.session.close.await_count, candidate.close.await_count), (2, 2))

    async def test_cancelled_open_failed_cleanup_without_registry_is_retryable(self):
        candidate = self.session(self.config)
        candidate.open.side_effect = asyncio.CancelledError()
        candidate.close = AsyncMock(side_effect=[OSError(), None])
        with patch.object(state, "session_factory", return_value=candidate):
            with self.assertRaises(asyncio.CancelledError):
                await state.apply_config(self.config)
        self.assertTrue(await state.remove_config("tv"))
        self.assertEqual(candidate.close.await_count, 2)
