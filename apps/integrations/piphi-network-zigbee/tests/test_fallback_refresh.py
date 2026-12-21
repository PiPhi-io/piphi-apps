from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from piphi_network_zigbee import state
from piphi_network_zigbee.routes import runtime


@pytest.fixture
def fallback(monkeypatch):
    topic = "zigbee2mqtt/hall"
    previous = {"mqtt_sequence": 10, "mqtt_generation": "g", "mqtt_journal_id": "j",
                "temperature_c": 19, "battery_percent": 80}
    entry = {"device_id": "0x00158d000000000a", "mqtt_topic": topic, "latest_state": previous}
    entries = {"hall": entry}
    updates = []

    def update(key, value, *, device_id):
        assert key == "hall" and device_id == entry["device_id"]
        updates.append(value)
        entry["latest_state"] = value

    registry = SimpleNamespace(entries=entries, get=entries.get, update_state=update)
    monkeypatch.setattr(state, "registry", registry)
    monkeypatch.setattr(runtime, "registry", registry)
    monkeypatch.setattr(runtime, "subscriber_for", lambda _: None)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: pytest.fail("local export"))

    async def refresh(*records, during_read=None, failure=None):
        async def messages(topics, *, after_sequence):
            assert topics == [topic] and after_sequence == 10
            if during_read:
                await during_read()
            if failure:
                raise failure("late failure")
            return {"sequence": 20, "binding_generation": "g", "journal_id": "j",
                    "messages": [{"topic": topic, "sequence": i, **record}
                                 for i, record in enumerate(records, 11)]}

        monkeypatch.setattr(runtime, "Zigbee2MqttSidecarClient",
                            lambda **kw: SimpleNamespace(mqtt_messages=messages))
        await runtime._refresh_mqtt_state()

    return previous, updates, refresh


@pytest.mark.anyio
async def test_fallback_merges_individually_valid_reports_before_advancing_cursor(fallback):
    previous, updates, refresh = fallback
    await refresh(
        {"payload": {"temperature": 21, "availability": "offline"}},
        {"payload": {"temperature": 22, "last_seen": 1700000000}},
        {"retain": True, "payload": {"temperature": 90}},
        {"payload": {"temperature": 91, "retained": True}},
        {"payload": {"temperature": 92, "ieee_address": "0x00158d000000000b"}},
        {"payload": "malformed"},
        {"payload": {"humidity": 55, "timestamp": 1700000001}},
    )
    result, = updates
    assert previous["temperature_c"] == 19
    assert result["temperature_c"] == 22 and result["humidity_percent"] == 55
    assert result["battery_percent"] == 80 and result["connected"] is True
    assert (result["mqtt_sequence"], result["mqtt_generation"], result["mqtt_journal_id"]) == (20, "g", "j")


@pytest.mark.anyio
async def test_stale_report_invalidates_entire_fallback_batch(fallback):
    _, updates, refresh = fallback
    with pytest.raises(HTTPException) as exc:
        await refresh({"payload": {"temperature": 22}}, {"payload": {"stale": True}})
    assert exc.value.status_code == 502
    result, = updates
    assert result["temperature_c"] == 19 and result["mqtt_sequence"] is None
    assert result["connected"] is False


@pytest.mark.anyio
async def test_offline_bridge_blocks_fallback_batch(fallback):
    previous, updates, refresh = fallback
    previous["bridge_available"] = False
    await refresh({"payload": {"temperature": 22}}, {"payload": {"humidity": 55}})
    result, = updates
    assert result["temperature_c"] == 19 and "humidity_percent" not in result
    assert result["mqtt_sequence"] == 20 and result["connected"] is False


@pytest.mark.anyio
@pytest.mark.parametrize("bad", [None, "invalid", "1e999"])
async def test_bad_brightness_drops_only_its_report(fallback, bad):
    _, updates, refresh = fallback
    await refresh({"payload": {"temperature": 22}},
                  {"payload": {"temperature": 90, "brightness": bad}},
                  {"payload": {"humidity": 55}})
    result, = updates
    assert result["temperature_c"] == 22 and result["humidity_percent"] == 55
    assert result["mqtt_sequence"] == 20 and "brightness_percent" not in result


@pytest.mark.anyio
@pytest.mark.parametrize("record", [
    {"retain": True, "payload": {"temperature": 99}},
    {"payload": {"retained": True, "temperature": 99}},
    {"payload": {"last_seen": 1700000000, "unknown": 3}},
    {"payload": {"brightness": None}},
    {"payload": {"temperature": "bad"}},
    {"payload": {"temperature": None}},
    {"payload": {"state": {}}},
    {"payload": {"state": "invalid"}},
    {"payload": {"availability": "invalid"}},
    {"payload": {"smoke": "invalid"}},
])
async def test_no_usable_report_advances_without_refreshing_cache(fallback, record):
    previous, updates, refresh = fallback
    previous.update(connected=True, last_seen_at="old")
    await refresh(record)
    result, = updates
    assert result["temperature_c"] == 19 and result["last_seen_at"] == "old"
    assert result["mqtt_sequence"] == 20 and result["connected"] is False
    assert result["availability_reason"] == "no_fresh_state"


@pytest.mark.anyio
@pytest.mark.parametrize("key", [
    "smoke", "gas", "water_leak", "occupancy", "carbon_monoxide", "tamper", "battery_low",
])
async def test_invalid_boolean_cannot_clear_cached_alarm_or_block_next_report(fallback, key):
    previous, updates, refresh = fallback
    previous[key] = True
    invalid = ["invalid", "open", "closed"]
    if key != "occupancy":
        invalid.extend(["occupied", "unoccupied"])
    await refresh(*({"payload": {key: token, "temperature": 90}} for token in invalid),
                  {"payload": {"humidity": 55}})
    result, = updates
    assert result[key] is True and result["temperature_c"] == 19
    assert result["humidity_percent"] == 55 and result["mqtt_sequence"] == 20


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [None, runtime.SidecarUnavailable, runtime.TopicScopeDenied])
@pytest.mark.parametrize("replace", [False, True])
async def test_late_read_cannot_overwrite_newer_snapshot_or_replacement(fallback, failure, replace):
    _, updates, refresh = fallback

    async def finish_newer_read():
        if replace:
            state.registry.entries["hall"] = dict(state.registry.entries["hall"])
        await refresh({"payload": {"temperature": 24}})

    late = refresh({"payload": {"temperature": 20}}, during_read=finish_newer_read, failure=failure)
    if failure:
        with pytest.raises(HTTPException) as exc:
            await late
        assert exc.value.status_code == 502
    else:
        await late
    result, = updates
    assert result["temperature_c"] == 24 and result["connected"] is True
    assert result["mqtt_sequence"] == 20
