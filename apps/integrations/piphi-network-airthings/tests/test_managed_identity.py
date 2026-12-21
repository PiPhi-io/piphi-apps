import json
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_airthings import runtime as state
from piphi_network_airthings.lifespan import startup_sync

pytestmark = pytest.mark.asyncio
CONTAINER = "container-1"


@pytest.mark.parametrize("missing", ["both", "PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_first_request_cannot_provision_runtime(async_client, monkeypatch, missing):
    auth = state.runtime.auth
    for name in ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"):
        if missing in ("both", name):
            monkeypatch.delenv(name)
    assert (await async_client.get("/health")).status_code == 200
    for path in ("/discover", "/config", "/config/sync", "/configs/sync", "/command"):
        response = await async_client.post(path, json={"container_id": CONTAINER, "configs": []})
        assert response.status_code == 503, path
        assert not auth.container_id and not auth.internal_token
    fetch = AsyncMock()
    await startup_sync(state.runtime, fetch)
    fetch.get.assert_not_called()


@pytest.mark.parametrize("name", ["X-Container-Id", "X-PiPhi-Integration-Token"])
async def test_repeated_or_joined_header_is_unauthorized(async_client, name):
    headers = async_client.headers
    for extra in (headers[name], "other", ""):
        request = async_client.build_request("GET", "/contract")
        request.headers = httpx.Headers([*request.headers.multi_items(), (name, extra)])
        assert (await async_client.send(request)).status_code == 401
    assert (await async_client.get("/contract", headers={name: headers[name] + ",other"})).status_code == 401


async def test_scope_aliases_before_model_parsing(async_client):
    both = {"container_id": CONTAINER, "containerId": CONTAINER}
    assert (await async_client.get("/contract", params=both)).status_code == 200
    assert (await async_client.post("/config/sync", json={**both, "configs": []})).status_code == 200
    for key in both:
        for value in ("other", "", None, 1):
            body = {"configs": [{"id": "test", "extras": [{**both, key: value}]}], **both}
            assert (await async_client.post("/config/sync", json=body)).status_code == 401
        assert (await async_client.get("/contract", params=[(key, CONTAINER)] * 2)).status_code == 401
        raw = '{"%s":"%s","%s":"%s"}' % (key, CONTAINER, key, CONTAINER)
        assert (await async_client.post("/command", content=raw)).status_code == 401


@pytest.mark.parametrize("scope", ["matching", "foreign", "duplicate", "nested", "missing-auth"])
async def test_mounted_snapshot_scope_before_reconciliation(tmp_path, monkeypatch, scope):
    path = tmp_path / "configs.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    if scope == "missing-auth":
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    current = {"id": "test", "client_id": "fixture", "client_secret": "fixture",
               "account_id": "fixture", "serial_number": "123", "container_id": CONTAINER}
    payload = {"container_id": CONTAINER, "containerId": "other" if scope == "foreign" else CONTAINER,
               "generation": 17, "configs": [current]}
    if scope == "nested":
        payload["configs"] = [{**current, "metadata": [{"containerId": "other"}]}]
    raw = json.dumps(payload)
    if scope == "duplicate":
        raw = '{"container_id":"other",' + raw[1:]
    path.write_text(raw)
    apply = AsyncMock()
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)
    response = httpx.Response(200, json=[{"config_data": current}])
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
        await startup_sync(state.runtime, client)
    if scope == "missing-auth":
        apply.assert_not_awaited()
        return
    apply.assert_awaited_once()
    assert apply.await_args.kwargs["snapshot"].generation is None


async def test_current_core_generation_controls_reconciliation(tmp_path, monkeypatch, async_client):
    current = {"id": "test", "client_id": "fixture", "client_secret": "fixture",
               "account_id": "fixture", "serial_number": "123", "container_id": CONTAINER}
    path = tmp_path / "configs.json"
    path.write_text(json.dumps({"container_id": CONTAINER, "configs": [current], "generation": 900}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    apply = AsyncMock()
    monkeypatch.setattr(state, "apply_config", apply)
    rows = [{"config_data": current, "runtime_delivery": {
        "desired_generation": 7, "applied_generation": 5, "runtime_reported_generation": 4,
    }}]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
        await startup_sync(state.runtime, client)
    apply.assert_awaited_once()
    for generation, expected in [(6, "stale_ignored"), (8, "synced")]:
        response = await async_client.post("/config/sync", json={
            "container_id": CONTAINER, "generation": generation, "configs": [current],
        })
        assert response.json()["status"] == expected
        assert response.json()["generation"] == max(7, generation)
    assert apply.await_count == 2


@pytest.mark.parametrize("generations", [(7, 8), (7, None), (True,), ("7",), (-1,)])
async def test_ambiguous_core_generation_cannot_activate(monkeypatch, generations):
    rows = [{"config_data": {"id": str(index), "client_id": "fixture", "client_secret": "fixture",
                             "account_id": "fixture", "serial_number": str(index)},
             "runtime_delivery": {"desired_generation": generation} if generation is not None else {}}
            for index, generation in enumerate(generations)]
    apply = AsyncMock()
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
        await startup_sync(state.runtime, client)
    apply.assert_not_awaited()


@pytest.mark.parametrize("alias", [CONTAINER, "other", None])
async def test_core_restore_uses_provisioned_identity(tmp_path, monkeypatch, alias):
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "absent.json"))
    apply = AsyncMock()
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)

    def core(request):
        assert request.headers["X-Container-Id"] == request.url.params["container_id"] == CONTAINER
        assert request.headers["X-PiPhi-Integration-Token"] == "runtime-token-1"
        return httpx.Response(200, json=[{"config_data": {
            "id": "fixture", "container_id": CONTAINER, "containerId": alias,
            "client_id": "fixture", "client_secret": "fixture",
            "account_id": "fixture", "serial_number": "123",
        }}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await startup_sync(state.runtime, client)
    assert apply.await_count == int(alias == CONTAINER)


@pytest.mark.parametrize("case", [
    "recover", "denied", "hold", "offline", "empty", "partial", "invalid", "apply-error", "changed",
])
async def test_startup_authority_and_sanitization(case, tmp_path, monkeypatch, caplog):
    canary = "synthetic-secret-canary"
    valid = {"id": "current", "client_id": "fixture", "client_secret": canary,
             "account_id": "fixture", "serial_number": "123"}
    invalid = {**valid, "id": "bad", "client_secret": [canary]}
    mounted = [{**valid, "id": "cached"}]
    if case == "recover":
        mounted.append(invalid)
    path = tmp_path / "configs.json"
    path.write_text(json.dumps({"container_id": CONTAINER, "configs": mounted}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    apply = AsyncMock()
    if case == "apply-error":
        apply.side_effect = ValueError(canary)
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)
    calls = []

    def core(request):
        calls.append(request.url.path)
        if case == "offline":
            raise httpx.ConnectError(canary)
        if case == "changed":
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "rotated")
        rows = [{"config_data": valid}]
        if case == "partial":
            rows.append({"config_data": None})
        if case == "invalid":
            rows.append({"config_data": invalid})
        status = {"denied": 403, "hold": 409}.get(case, 200)
        return httpx.Response(status, json=[] if case == "empty" else rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        try:
            await startup_sync(state.runtime, client)
        except Exception as exc:
            assert canary not in str(exc), "startup exposed credential material"
            raise
    assert len(calls) == 1
    assert canary not in caplog.text
    if case in ("recover", "apply-error"):
        apply.assert_awaited_once()
        assert [cfg.id for cfg in apply.await_args.kwargs["snapshot"].configs] == ["current"]
    else:
        apply.assert_not_awaited()
