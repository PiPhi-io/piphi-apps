from __future__ import annotations

import json

import pytest

from piphi_network_aqara import runtime
from piphi_network_aqara.cloud.client import AqaraCloudAuthError
from piphi_network_aqara.cloud.models import AqaraAuthTokens
from piphi_network_aqara.persistence import AqaraConfigStore


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_fails", [False, True])
async def test_rotated_tokens_are_persisted_before_retry(
    fake_cloud_client, monkeypatch, tmp_path, retry_fails
) -> None:
    store = AqaraConfigStore(tmp_path / "configs.json")
    monkeypatch.setattr(runtime, "config_store", store)
    config = {
        "id": "fixture-config",
        "region": "us",
        "app_id": "fixture-app",
        "key_id": "fixture-key",
        "app_key": "fixture-secret",
        "access_token": "old-access",
        "refresh_token": "old-refresh",
        "open_id": "fixture-account",
        "did": "fixture-device",
    }
    entry = {"config_id": config["id"], **config, "config": dict(config)}
    runtime.registry.set(config["id"], entry)
    store.save({config["id"]: config})

    async def refresh(credentials):
        assert credentials.refresh_token == "old-refresh"
        return AqaraAuthTokens(
            access_token="new-access", refresh_token="new-refresh", open_id="fixture-account"
        )

    monkeypatch.setattr(fake_cloud_client, "refresh_access_token", refresh)
    attempts = []

    async def operation(credentials):
        attempts.append(credentials.access_token)
        if credentials.access_token == "old-access":
            raise AqaraCloudAuthError("expired token")
        # Read the actual on-disk payload, independent of POSIX permission checks.
        persisted = json.loads(store.path.read_text(encoding="utf-8"))["configs"][config["id"]]
        assert persisted["access_token"] == "new-access"
        assert persisted["refresh_token"] == "new-refresh"
        assert persisted["open_id"] == "fixture-account"
        if retry_fails:
            raise AqaraCloudAuthError("rejected new token")
        return "fixture-result"

    if retry_fails:
        with pytest.raises(AqaraCloudAuthError, match="rejected the refreshed"):
            await runtime._call_with_entry_refresh(entry, operation)
    else:
        assert await runtime._call_with_entry_refresh(entry, operation) == "fixture-result"
    assert attempts == ["old-access", "new-access"]


@pytest.mark.parametrize("device_state, connected", [(0, False), (1, True), (None, True)])
def test_snapshot_preserves_explicit_offline_device_state(device_state, connected) -> None:
    snapshot = runtime._build_snapshot(
        entry={"did": "fixture-device", "device_state": device_state},
        resources=[],
        values=[],
    )
    assert snapshot["state"]["connected"] is connected
