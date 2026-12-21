import asyncio
import gc
import json

import httpx
import pytest

from piphi_network_aqara import runtime
from piphi_network_aqara.cloud.client import AqaraCloudAuthError, AqaraCloudRequestError
from piphi_network_aqara.cloud.models import AqaraAuthTokens, AqaraCloudDevice
from piphi_network_aqara.lifespan import startup_sync


def config(device):
    return {
        "id": device, "did": device, "region": "us", "open_id": "owner", "app_id": "app",
        "app_key": "private-canary", "key_id": "key", "access_token": "expired", "refresh_token": "spent",
    }


def sensor(did):
    return AqaraCloudDevice(did=did, name="Sensor", model="lumi.sensor_ht", state=1)


def rotated():
    return AqaraAuthTokens(access_token="fresh", refresh_token="rotated", open_id="owner", expires_in=60)


@pytest.mark.asyncio
async def test_uncertain_refresh_survives_poll_restart_and_stale_replay(fake_cloud_client, async_client, monkeypatch):
    for did in "ab":
        fake_cloud_client.devices[did] = sensor(did)
        (await async_client.post("/config", json=config(did))).raise_for_status()
    attempts = []
    markers = []

    async def read(credentials, **kwargs):
        if credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        return []

    async def lost(credentials):
        attempts.append(credentials.refresh_token)
        markers.append(json.loads(runtime.config_store.path.read_text()).get("uncertain_refresh"))
        raise AqaraCloudRequestError("response lost")

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", lost)
    for did in "ab":
        with pytest.raises((AqaraCloudAuthError, AqaraCloudRequestError)):
            await runtime._read_and_store(did)
        await asyncio.sleep(0)
        gc.collect()
    reason = runtime.registry.get("a")["reauth_reason"]
    await runtime.reset_runtime_state()
    monkeypatch.setattr(runtime, "config_store", type(runtime.config_store)(runtime.config_store.path))

    async def devices(credentials):
        if credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        return list(fake_cloud_client.devices.values())

    monkeypatch.setattr(fake_cloud_client, "list_devices", devices)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as peer:
        await startup_sync(runtime.runtime, peer)
    assert attempts == ["spent"]
    assert markers[0] and "spent" not in str(markers)
    assert reason == "refresh_uncertain"
    for changes in ({"access_token": "fresh"}, {"refresh_token": "new"}, {"access_token": "fresh", "refresh_token": None}):
        assert (await async_client.post("/config", json={**config("a"), **changes})).is_error
    from piphi_network_aqara import app as application
    from fake_api import FakeAqaraTransport

    peer = FakeAqaraTransport()
    peer.open_id = "owner"
    monkeypatch.setattr(application, "_oauth_transport", peer)
    monkeypatch.setenv("PIPHI_AQARA_APP_ID", "app")
    monkeypatch.setenv("PIPHI_AQARA_KEY_ID", "key")
    monkeypatch.setenv("PIPHI_AQARA_APP_KEY", "private-canary")
    monkeypatch.setenv("PIPHI_AQARA_REDIRECT_URI", "https://fixture.invalid/oauth/callback")
    start = await async_client.post("/oauth/start", json={"region": "us", "reauth_config_id": "a"})
    callback = await async_client.get("/oauth/callback", params={"state": start.json()["state"], "code": "fixture-code"})
    replacement = {"id": "a", "did": "a", "oauth_session": callback.json()["oauth_session"]}
    (await async_client.post("/config", json=replacement)).raise_for_status()
    await runtime._read_and_store("a")
    assert runtime.registry.get("a")["auth_state"] == "authenticated"
    denied = await async_client.post("/discover", json={"inputs": config("a")})
    assert denied.status_code == 401 and "uncertain" in denied.text and "spent" not in denied.text
    assert attempts == ["spent"]


@pytest.mark.asyncio
async def test_lost_discovery_refresh_cannot_be_resubmitted_after_restart(fake_cloud_client, async_client, monkeypatch):
    attempts = []

    async def expired(credentials):
        raise AqaraCloudAuthError("expired")

    async def lost(credentials):
        attempts.append(credentials.refresh_token)
        raise AqaraCloudRequestError("response lost")

    monkeypatch.setattr(fake_cloud_client, "list_devices", expired)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", lost)
    for _ in range(2):
        assert (await async_client.post("/discover", json={"inputs": config("a")})).is_error
        await runtime.reset_runtime_state()
        monkeypatch.setattr(runtime, "config_store", type(runtime.config_store)(runtime.config_store.path))
    assert attempts == ["spent"]
    assert "spent" not in runtime.config_store.path.read_text()


@pytest.mark.asyncio
async def test_refresh_publication_failure_keeps_uncertainty(fake_cloud_client, async_client, monkeypatch):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()
    original = runtime.config_store.save
    attempts = []

    def fail_publication(configs):
        if configs["a"]["refresh_token"] == "rotated":
            raise OSError("disk full")
        original(configs)

    async def expired(*args, **kwargs):
        raise AqaraCloudAuthError("expired")

    async def rotate(credentials):
        attempts.append(credentials.refresh_token)
        return rotated()

    monkeypatch.setattr(runtime.config_store, "save", fail_publication)
    monkeypatch.setattr(fake_cloud_client, "resource_values", expired)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    with pytest.raises(AqaraCloudAuthError, match="uncertain"):
        await runtime._read_and_store("a")
    assert runtime.config_store.load()["a"]["refresh_token"] == "spent"
    await runtime.reset_runtime_state()
    monkeypatch.setattr(fake_cloud_client, "list_devices", expired)
    assert (await async_client.post("/config", json=config("a"))).status_code == 401
    assert attempts == ["spent"]


@pytest.mark.asyncio
async def test_refresh_marker_failure_prevents_submission(fake_cloud_client, async_client, monkeypatch):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()

    async def expired(*args, **kwargs):
        raise AqaraCloudAuthError("expired")

    async def unexpected(*args):
        pytest.fail("refresh submitted without durable marker")

    def failed_save(configs):
        raise OSError("disk full")

    monkeypatch.setattr(fake_cloud_client, "resource_values", expired)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", unexpected)
    monkeypatch.setattr(runtime.config_store, "save", failed_save)
    with pytest.raises(AqaraCloudRequestError):
        await runtime._read_and_store("a")


@pytest.mark.asyncio
async def test_padded_ids_normalized_on_setup_and_legacy_rotation(fake_cloud_client, async_client, monkeypatch):
    padded = {**config("a"), "app_id": " app ", "key_id": "\tkey "}
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=padded)).raise_for_status()
    stored = runtime.config_store.load()["a"]
    assert (stored["app_id"], stored["key_id"]) == ("app", "key")
    runtime.config_store.save({"a": padded})

    async def read(credentials, **kwargs):
        if credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        return []

    async def rotate(credentials):
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    await runtime._read_and_store("a")
    stored = runtime.config_store.load()["a"]
    assert (stored["app_id"], stored["key_id"], stored["refresh_token"]) == ("app", "key", "rotated")
    response = await async_client.post("/configs/sync", json={"container_id": "scope", "configs": [padded]})
    response.raise_for_status()
    assert runtime.config_store.load()["a"]["access_token"] == "fresh"


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["poll", "enumerate"])
@pytest.mark.parametrize("other_owner", ["other", "owner"])
async def test_single_use_refresh_shared_across_devices_without_blocking_other_accounts(
    fake_cloud_client, async_client, monkeypatch, second, other_owner,
):
    for did in ("a", "b", "c"):
        fake_cloud_client.devices[did] = sensor(did)
        record = config(did)
        if did == "c":
            record.update(open_id=other_owner, refresh_token="other-grant")
        (await async_client.post("/config", json=record)).raise_for_status()
    started, contender, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts = []

    async def read(credentials, *, subject_id, **kwargs):
        if credentials.access_token == "expired":
            if subject_id == "b":
                contender.set()
            raise AqaraCloudAuthError("expired")
        return []

    async def devices(credentials):
        if credentials.access_token == "expired":
            contender.set()
            raise AqaraCloudAuthError("expired")
        return list(fake_cloud_client.devices.values())

    async def rotate(credentials):
        attempts.append(credentials.refresh_token)
        if credentials.refresh_token == "other-grant":
            return AqaraAuthTokens(access_token="other-new", refresh_token="other-next", open_id=other_owner)
        started.set()
        await release.wait()
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "list_devices", devices)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    async with asyncio.timeout(5):
        first = asyncio.create_task(runtime._read_and_store("a"))
        await started.wait()
        other = asyncio.create_task(
            runtime._read_and_store("b") if second == "poll"
            else async_client.post("/discover", json={"inputs": config("b")})
        )
        try:
            await contender.wait()
            await runtime._read_and_store("c")
        finally:
            release.set()
            _, result = await asyncio.gather(first, other)
    if second == "enumerate":
        result.raise_for_status()
    assert attempts == ["spent", "other-grant"]
    assert [runtime.registry.get(key)["access_token"] for key in "abc"] == ["fresh", "fresh", "other-new"]
    assert [runtime.config_store.load()[key]["refresh_token"] for key in "abc"] == ["rotated", "rotated", "other-next"]


@pytest.mark.asyncio
async def test_enumerating_registered_grant_requires_its_durable_target(fake_cloud_client, async_client, monkeypatch):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()
    runtime.config_store.remove("a")
    attempts = []

    async def devices(credentials):
        raise AqaraCloudAuthError("expired")

    async def rotate(credentials):
        attempts.append(credentials.refresh_token)
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "list_devices", devices)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    result = await async_client.post("/discover", json={"inputs": config("a")})
    assert result.status_code == 502
    assert not attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["a", "b"])
async def test_suspended_snapshot_cannot_overwrite_rotated_grant(fake_cloud_client, async_client, monkeypatch, target):
    fake_cloud_client.devices["a"] = sensor("a")
    fake_cloud_client.devices["b"] = sensor("b")
    (await async_client.post("/config", json=config("a"))).raise_for_status()
    paused, resume = asyncio.Event(), asyncio.Event()

    async def read(credentials, **kwargs):
        if not paused.is_set():
            paused.set()
            await resume.wait()
        elif credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        return []

    async def rotate(credentials):
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    async with asyncio.timeout(5):
        replay = asyncio.create_task(async_client.post("/configs/sync", json={
            "container_id": "scope", "generation": 6,
            "configs": [{**config(target), "poll_interval_seconds": 120}],
        }))
        try:
            await paused.wait()
            await runtime._read_and_store("a")
            assert runtime.config_store.load()["a"]["refresh_token"] == "rotated"
        finally:
            resume.set()
            (await replay).raise_for_status()
    stored = runtime.config_store.load()[target]
    assert (stored["access_token"], stored["refresh_token"], stored["poll_interval_seconds"]) == ("fresh", "rotated", 120)
    assert runtime.registry.get(target)["refresh_token"] == "rotated"


@pytest.mark.asyncio
async def test_older_snapshot_finishing_last_cannot_roll_back_generation(fake_cloud_client, async_client, monkeypatch):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()
    paused, resume = asyncio.Event(), asyncio.Event()

    async def read(credentials, **kwargs):
        if not paused.is_set():
            paused.set()
            await resume.wait()
        return []

    async def sync(generation, interval):
        return await async_client.post("/configs/sync", json={
            "container_id": "scope", "generation": generation,
            "configs": [{**config("a"), "poll_interval_seconds": interval}],
        })

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    async with asyncio.timeout(5):
        old = asyncio.create_task(sync(6, 120))
        try:
            await paused.wait()
            (await sync(7, 240)).raise_for_status()
        finally:
            resume.set()
            response = await old
    assert runtime.config_store.load()["a"]["poll_interval_seconds"] == 240
    assert runtime.config_store.generation == 7
    assert runtime.runtime.process_state.current_generation == 7
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_empty_replay_rechecks_persisted_generation_before_pruning(async_client):
    runtime.config_store.save({"a": config("a")})
    runtime.config_store.mark_generation(9)
    await runtime.reset_runtime_state()
    result = await async_client.post("/configs/sync", json={
        "container_id": "scope", "generation": 8, "configs": [],
    })
    assert set(runtime.config_store.load()) == {"a"}
    assert runtime.config_store.generation == 9
    assert result.json()["status"] == "stale_ignored"


@pytest.mark.asyncio
async def test_wrong_account_refresh_does_not_publish_or_persist(fake_cloud_client, async_client, monkeypatch):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()

    async def read(credentials, **kwargs):
        raise AqaraCloudAuthError("expired")

    async def rotate(credentials):
        return AqaraAuthTokens(access_token="foreign", refresh_token="foreign-refresh", open_id="foreign-owner")

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    with pytest.raises(AqaraCloudAuthError):
        await runtime._read_and_store("a")
    assert runtime.registry.get("a")["reauth_reason"] == "account_identity_changed"
    assert runtime.config_store.load()["a"]["access_token"] == "expired"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["remove", "cancel-poll", "replace"])
async def test_rotation_survives_departing_initiator(fake_cloud_client, async_client, monkeypatch, action):
    for did in ("a", "b", "c"):
        fake_cloud_client.devices[did] = sensor(did)
        record = config(did)
        if did == "c":
            record.update(access_token="separate", refresh_token="separate-grant")
        (await async_client.post("/config", json=record)).raise_for_status()

    started, release, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts, reads = [], []

    async def read(credentials, *, subject_id, **kwargs):
        reads.append((subject_id, credentials.access_token))
        if credentials.access_token == "expired":
            if subject_id == "b":
                waiting.set()
            raise AqaraCloudAuthError("expired")
        if subject_id == "b":
            assert runtime.config_store.load()["b"]["refresh_token"] == "rotated"
        return []

    async def rotate(credentials):
        attempts.append(credentials.refresh_token)
        started.set()
        await release.wait()
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    original = runtime.registry.get("a")
    async with asyncio.timeout(5):
        if action == "cancel-poll":
            # Put the scheduled poll into its read phase without a real timer.
            sleeper = runtime.poll_tasks.pop("a")
            sleeper.cancel()
            await asyncio.gather(sleeper, return_exceptions=True)
        initiator = asyncio.create_task(runtime._read_and_store("a"))
        if action == "cancel-poll":
            runtime.poll_tasks["a"] = initiator
        await started.wait()
        survivor = asyncio.create_task(runtime._read_and_store("b"))
        try:
            await waiting.wait()
            if action == "replace":
                replacement = {**config("a"), "access_token": "replacement", "refresh_token": "replacement-grant"}
                (await async_client.post("/config", json=replacement)).raise_for_status()
            else:
                (await async_client.post("/deconfigure", json={"config": {"id": "a"}})).raise_for_status()
        finally:
            release.set()
            stale, result = await asyncio.gather(initiator, survivor, return_exceptions=True)

    saved = runtime.config_store.load()
    assert saved["b"]["refresh_token"] == "rotated"
    assert runtime.registry.get("b")["access_token"] == "fresh"
    assert saved["c"]["refresh_token"] == "separate-grant"
    assert attempts == ["spent"]
    assert isinstance(stale, asyncio.CancelledError if action == "cancel-poll" else AqaraCloudRequestError)
    assert not isinstance(result, BaseException)
    assert ("a", "fresh") not in reads
    assert ("b", "fresh") in reads
    completed_reads = list(reads)
    with pytest.raises(AqaraCloudRequestError):
        await runtime._fetch_device_snapshot(original)
    assert reads == completed_reads
    if action == "replace":
        assert saved["a"]["refresh_token"] == "replacement-grant"
    else:
        assert "a" not in saved and runtime.registry.get("a") is None
        assert "a" not in runtime.registry.state_snapshots
    await runtime.reset_runtime_state()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        await startup_sync(runtime.runtime, client)
    assert set(runtime.registry.ids()) == set(saved)
    assert runtime.registry.get("b")["refresh_token"] == "rotated"
    assert attempts == ["spent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["rejected-refresh", "retry-read"])
async def test_late_result_cannot_recreate_removed_device(
    fake_cloud_client, async_client, monkeypatch, caplog, phase,
):
    for did in ("a", "b"):
        fake_cloud_client.devices[did] = sensor(did)
        (await async_client.post("/config", json=config(did))).raise_for_status()
    paused, release = asyncio.Event(), asyncio.Event()

    async def read(credentials, **kwargs):
        if credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        paused.set()
        await release.wait()
        return []

    async def rotate(credentials):
        if phase == "rejected-refresh":
            paused.set()
            await release.wait()
            raise AqaraCloudAuthError("rejected private-canary")
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    async with asyncio.timeout(5):
        task = asyncio.create_task(runtime._read_and_store("a"))
        try:
            await paused.wait()
            await runtime.remove_config("a")
        finally:
            release.set()
            result, = await asyncio.gather(task, return_exceptions=True)
    assert "private-canary" not in caplog.text
    assert "a" not in runtime.registry.state_snapshots and "a" not in runtime.poll_status
    assert set(runtime.config_store.load()) == {"b"}
    assert isinstance(result, (AqaraCloudRequestError, AqaraCloudAuthError))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["removed", "replaced"])
async def test_missing_rotation_target_fails_before_retry(fake_cloud_client, async_client, monkeypatch, change):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()
    reads = []

    async def read(credentials, **kwargs):
        reads.append(credentials.access_token)
        if credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        return []

    async def rotate(credentials):
        if change == "removed":
            runtime.config_store.remove("a")
        else:
            runtime.config_store.put("a", {**config("a"), "access_token": "newer", "refresh_token": "newer-grant"})
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    with pytest.raises(AqaraCloudRequestError):
        await runtime._read_and_store("a")
    assert reads == ["expired"]
    if change == "removed":
        assert not runtime.config_store.load()
    else:
        assert runtime.config_store.load()["a"]["refresh_token"] == "newer-grant"


@pytest.mark.asyncio
async def test_late_auth_failure_rereads_disk_instead_of_reusing_spent_token(fake_cloud_client, async_client, monkeypatch):
    fake_cloud_client.devices["a"] = sensor("a")
    (await async_client.post("/config", json=config("a"))).raise_for_status()
    paused, release = asyncio.Event(), asyncio.Event()
    attempts = []

    async def read(credentials, **kwargs):
        if credentials.access_token == "expired":
            if not paused.is_set():
                paused.set()
                await release.wait()
            raise AqaraCloudAuthError("expired")
        return []

    async def rotate(credentials):
        attempts.append(credentials.refresh_token)
        return rotated()

    monkeypatch.setattr(fake_cloud_client, "resource_values", read)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    async with asyncio.timeout(5):
        late = asyncio.create_task(runtime._read_and_store("a"))
        await paused.wait()
        try:
            await runtime._read_and_store("a")
        finally:
            release.set()
            await late
    assert attempts == ["spent"]


@pytest.mark.asyncio
async def test_partial_restore_preserves_all_entries_and_continues(fake_cloud_client, async_client):
    saved = {did: config(did) for did in ("a", "b", "c")}
    runtime.config_store.save(saved)
    fake_cloud_client.devices = {did: sensor(did) for did in ("a", "c")}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        await startup_sync(runtime.runtime, client)
    assert set(runtime.config_store.load()) == {"a", "b", "c"}
    assert set(runtime.registry.ids()) == {"a", "c"}
    (await async_client.post("/deconfigure", json={"config": {"id": "b"}})).raise_for_status()
    assert set(runtime.config_store.load()) == {"a", "c"}


@pytest.mark.asyncio
async def test_partial_core_rehydrate_never_prunes_other_grants(fake_cloud_client):
    runtime.runtime.auth.update(container_id="scope", internal_token="runtime-secret")
    fake_cloud_client.devices = {did: sensor(did) for did in ("a", "b")}
    runtime.config_store.save({
        "a": {**config("a"), "access_token": "fresh", "refresh_token": "rotated"},
        "b": config("b"),
    })
    rows = [
        {"config_data": config("unavailable")},
        {"config_data": {**config("a"), "poll_interval_seconds": 120}},
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
        await startup_sync(runtime.runtime, client)
    assert set(runtime.registry.ids()) == {"a", "b"}
    assert runtime.registry.get("a")["poll_interval_seconds"] == 120
    assert runtime.config_store.load()["a"]["refresh_token"] == "rotated"
    assert runtime.config_store.load()["b"]["refresh_token"] == "spent"


@pytest.mark.asyncio
async def test_enumeration_rotation_is_durable_before_retry(fake_cloud_client, monkeypatch, async_client):
    unrelated = {**config("c"), "open_id": "another-account"}
    runtime.config_store.save({"a": config("a"), "b": config("b"), "c": unrelated})
    seen = []

    async def enumerate_devices(credentials):
        if credentials.access_token == "expired":
            raise AqaraCloudAuthError("expired")
        seen.append(runtime.config_store.load()["a"]["refresh_token"])
        raise AqaraCloudRequestError("unavailable")

    async def rotate(credentials):
        return AqaraAuthTokens(access_token="fresh", refresh_token="rotated", open_id="owner", expires_in=60)

    monkeypatch.setattr(fake_cloud_client, "list_devices", enumerate_devices)
    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", rotate)
    response = await async_client.post("/config", json=config("a"))
    assert response.status_code == 502
    assert seen == ["rotated"]
    assert runtime.config_store.load()["b"]["refresh_token"] == "rotated"
    assert runtime.config_store.load()["c"] == unrelated


@pytest.mark.asyncio
async def test_stale_snapshot_cannot_undo_local_rotation(async_client, fake_cloud_client):
    fake_cloud_client.devices["a"] = sensor("a")
    runtime.config_store.save({"a": {**config("a"), "access_token": "fresh", "refresh_token": "rotated"}})
    incoming = {**config("a"), "poll_interval_seconds": 120}
    response = await async_client.post("/configs/sync", json={
        "container_id": "scope", "generation": 2, "configs": [incoming],
    })
    response.raise_for_status()
    entry = runtime.registry.get("a")
    assert (entry["access_token"], entry["refresh_token"], entry["poll_interval_seconds"]) == ("fresh", "rotated", 120)
    assert runtime.config_store.load()["a"]["refresh_token"] == "rotated"
    await runtime.reset_runtime_state()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        await startup_sync(runtime.runtime, client)
    (await async_client.post("/configs/sync", json={"container_id": "scope", "generation": 1, "configs": []})).raise_for_status()
    assert "a" in runtime.config_store.load()


@pytest.mark.asyncio
async def test_rejected_snapshot_cannot_erase_other_credentials(async_client, fake_cloud_client):
    fake_cloud_client.devices = {did: sensor(did) for did in ("a", "b")}
    for did in ("a", "b"):
        (await async_client.post("/config", json=config(did))).raise_for_status()
    result = await async_client.post("/configs/sync", json={
        "container_id": "scope", "generation": 3, "configs": [{**config("a"), "open_id": "another-account"}],
    })
    assert result.status_code == 409
    assert set(runtime.config_store.load()) == {"a", "b"}
    assert set(runtime.registry.ids()) == {"a", "b"}
    accepted = await async_client.post("/configs/sync", json={
        "container_id": "scope", "generation": 3, "configs": [config("a")],
    })
    accepted.raise_for_status()
    assert set(runtime.config_store.load()) == {"a"}
    assert runtime.registry.ids() == ["a"]


@pytest.mark.asyncio
async def test_runtime_token_does_not_enter_saved_cloud_config(async_client, fake_cloud_client):
    fake_cloud_client.devices["a"] = sensor("a")
    response = await async_client.post("/config", json={**config("a"), "internal_token": "runtime-canary"})
    response.raise_for_status()
    assert "runtime-canary" not in runtime.config_store.path.read_text()


@pytest.mark.asyncio
async def test_rejected_setup_does_not_echo_provider_secrets(async_client, fake_cloud_client, monkeypatch):
    async def rejected(credentials):
        raise AqaraCloudRequestError(f"provider echoed {credentials.app_key}")

    monkeypatch.setattr(fake_cloud_client, "list_devices", rejected)
    response = await async_client.post("/config", json=config("a"))
    assert response.status_code == 502
    assert "private-canary" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path,payload", [
    ("/config", {"app_key": "private-canary"}),
    ("/configs/sync", {"container_id": "scope", "configs": [{"id": "a", "refresh_token": "private-canary"}]}),
    ("/oauth/start", ["private-canary"]),
])
async def test_validation_never_echoes_secret_input(async_client, path, payload):
    result = await async_client.post(path, json=payload)
    assert result.status_code == 422
    assert "private-canary" not in result.text


@pytest.mark.asyncio
async def test_runtime_identity_cannot_be_rebound_by_request(async_client, monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "original")
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    runtime.runtime.auth.update(container_id="original", internal_token="runtime-secret")
    for headers, payload in [
        ({"X-Container-Id": "foreign"}, {"container_id": "original"}),
        ({}, {"container_id": "foreign"}),
        ({}, {"container_id": "original", "configs": [{**config("a"), "container_id": "foreign"}]}),
    ]:
        response = await async_client.post("/configs/sync", headers=headers, json=payload)
        assert response.status_code == 403
    assert (await async_client.get("/health")).json()["runtime"]["container_id"] == "original"

