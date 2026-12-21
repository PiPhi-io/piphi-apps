import pytest

from piphi_rtl433_bridge.config import (
    build_bridge_config,
    build_model_packets_topic,
    build_packet_envelope,
    build_packets_topic,
    load_bridge_config,
    parse_extra_headers,
    parse_frequency_selection,
    parse_protocol_ids,
    reconfigure_bridge_config,
    resolve_frequency,
    validate_receiver_gain,
    validate_rtlsdr_device,
)


def test_persisted_radio_configuration_is_restored(tmp_path, monkeypatch) -> None:
    state_path = tmp_path / "radio.json"
    state_path.write_text(
        '{"frequency":"868M","rtlsdr_device":"serial=restored","receiver_gain":"24.5","rtl433_protocols":"40,41"}\n'
    )
    monkeypatch.setenv("PIPHI_RTL433_STATE_PATH", str(state_path))

    config = load_bridge_config()

    assert config.frequency == "868M"
    assert config.rtl_sdr_device == "serial=restored"
    assert config.receiver_gain == "24.5"
    assert config.protocol_ids == ("40", "41")


@pytest.mark.parametrize("value", ["true", " YES ", "1", "on", "false", "0", "", "invalid"])
def test_legacy_simulation_rejected_before_state_read(monkeypatch, tmp_path, value) -> None:
    monkeypatch.setenv("RTL433_SIMULATION_MODE", value)
    monkeypatch.setenv("PIPHI_RTL433_STATE_PATH", str(tmp_path / "radio.json"))
    monkeypatch.setattr(type(tmp_path), "read_text", lambda _: pytest.fail("read radio state"))
    with pytest.raises(ValueError, match="RTL433_SIMULATION_MODE"):
        load_bridge_config()


@pytest.mark.parametrize("key", ["simulation_mode", "RTL433_SIMULATION_MODE"])
def test_legacy_simulation_in_state_does_not_fall_back_to_radio(tmp_path, monkeypatch, key):
    state = tmp_path / "radio.json"
    state.write_text(f'{{"{key}":true,"frequency":"915M"}}')
    monkeypatch.setenv("PIPHI_RTL433_STATE_PATH", str(state))
    with pytest.raises(ValueError, match=key):
        load_bridge_config()


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        "{}",
        '{"frequency":"bad"}',
        '{"frequency":"-915M"}',
        '{"rtl433_protocols":"; ,;"}',
        '{"frequency":null}',
        '{"receiver_gain":false}',
        '{"rtlsdr_device":""}',
        '{"rtl433_protocols":"400"}',
        '{"frequency":"915M","unknown":"secret"}',
        '{"frequency":"bad","frequency":"915M"}',
    ],
)
def test_invalid_state_never_falls_back_to_hardware(tmp_path, monkeypatch, text):
    path = tmp_path / "radio.json"
    path.write_text(text)
    monkeypatch.setenv("PIPHI_RTL433_STATE_PATH", str(path))
    with pytest.raises(ValueError, match="state") as error:
        load_bridge_config()
    assert "secret" not in str(error.value)


def test_unreadable_state_is_not_first_boot(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPHI_RTL433_STATE_PATH", str(tmp_path / "missing.json"))
    assert load_bridge_config().frequency == "433.92M"
    monkeypatch.setenv("PIPHI_RTL433_STATE_PATH", str(tmp_path))
    with pytest.raises(ValueError, match="state"):
        load_bridge_config()


@pytest.mark.parametrize(
    "url",
    [
        "https://user:private@runtime.test/ingest/rtl433",
        "https://runtime.test/?token=private",
        "file:///private",
        "http://runtime.test:bad/ingest/rtl433",
        "http://runtime.test/#private",
        "http://runtime.test:0/ingest/rtl433",
        "http://runtime.test:65536/ingest/rtl433",
    ],
)
def test_invalid_environment_destination_is_rejected_without_echoing_url(monkeypatch, url):
    monkeypatch.setenv("RUNTIME_INGEST_URL", url)
    monkeypatch.setenv("RTL433_INGEST_TOKEN", "private-token")
    with pytest.raises(ValueError, match="RUNTIME_INGEST_URL") as error:
        load_bridge_config()
    assert "private" not in str(error.value)


def test_token_overrides_case_variants_and_stays_private(monkeypatch):
    monkeypatch.setenv("RTL433_INGEST_TOKEN", "private-token")
    monkeypatch.setenv("BRIDGE_EXTRA_HEADERS_JSON", '{"x-piphi-bridge-token":"spoof"}')
    monkeypatch.setenv("MQTT_PASSWORD", "private-password")
    config = reconfigure_bridge_config(load_bridge_config(), frequency="915M")
    assert config.extra_headers == {"X-PiPhi-Bridge-Token": "private-token"}
    assert "private" not in repr(config)


def test_load_bridge_config_builds_validated_command_and_headers(monkeypatch) -> None:
    monkeypatch.setenv("HTTP_FORWARD_ENABLED", "true")
    monkeypatch.setenv("RUNTIME_INGEST_URL", "http://runtime.test/ingest/rtl433")
    monkeypatch.setenv("BRIDGE_EXTRA_HEADERS_JSON", '{"X-Test": "true"}')
    monkeypatch.setenv("MQTT_ENABLED", "false")
    monkeypatch.setenv("MQTT_HOSTNAME", "mqtt.test")
    monkeypatch.setenv("MQTT_PORT", "1884")

    config = load_bridge_config()

    assert config.http_forward_enabled is True
    assert config.rtl433_command == ["rtl_433", "-F", "json", "-f", "433.92M"]
    assert config.runtime_ingest_url == "http://runtime.test/ingest/rtl433"
    assert config.extra_headers == {"X-Test": "true"}
    assert config.mqtt_enabled is False
    assert config.mqtt_hostname == "mqtt.test"
    assert config.mqtt_port == 1884


def test_load_bridge_config_builds_friendly_default_rtl433_command(monkeypatch) -> None:
    monkeypatch.delenv("RTL433_COMMAND", raising=False)

    config = load_bridge_config()

    assert config.radio_band == "433mhz"
    assert config.frequency == "433.92M"
    assert config.rtl433_command == ["rtl_433", "-F", "json", "-f", "433.92M"]


def test_load_bridge_config_supports_915mhz_preset(monkeypatch) -> None:
    monkeypatch.delenv("RTL433_COMMAND", raising=False)
    monkeypatch.setenv("RADIO_BAND", "915mhz")
    monkeypatch.setenv("RTLSDR_DEVICE", "1")
    monkeypatch.setenv("RECEIVER_GAIN", "32.8")
    monkeypatch.setenv("RTL433_PROTOCOLS", "40, 41")

    config = load_bridge_config()

    assert config.frequency == "915M"
    assert config.protocol_ids == ("40", "41")
    assert config.rtl433_command == [
        "rtl_433",
        "-F",
        "json",
        "-f",
        "915M",
        "-d",
        "1",
        "-g",
        "32.8",
        "-R",
        "40",
        "-R",
        "41",
    ]


def test_build_bridge_config_uses_explicit_values() -> None:
    config = build_bridge_config(
        http_forward_enabled=False,
        runtime_ingest_url="http://runtime.example/ingest/rtl433",
        forward_timeout_seconds=12.0,
        retry_delay_seconds=4.0,
        startup_delay_seconds=1.5,
        extra_headers_json='{"X-PiPhi":"bridge"}',
        extra_headers={"X-Env": "override"},
        mqtt_enabled=True,
        mqtt_hostname="mqtt.example",
        mqtt_port=2883,
        mqtt_client_id="bridge-1",
        mqtt_qos=1,
        mqtt_topic_root="piphi/sources/rtl433",
    )

    assert config.http_forward_enabled is False
    assert config.runtime_ingest_url == "http://runtime.example/ingest/rtl433"
    assert config.rtl433_command == ["rtl_433", "-F", "json", "-f", "433.92M"]
    assert config.extra_headers == {"X-PiPhi": "bridge", "X-Env": "override"}
    assert config.mqtt_enabled is True
    assert config.mqtt_hostname == "mqtt.example"
    assert config.mqtt_port == 2883
    assert config.mqtt_client_id == "bridge-1"
    assert config.mqtt_qos == 1


def test_build_bridge_config_uses_custom_frequency() -> None:
    config = build_bridge_config(
        http_forward_enabled=True,
        runtime_ingest_url="http://runtime.example/ingest/rtl433",
        radio_band="custom",
        custom_frequency="344.975M",
        forward_timeout_seconds=10.0,
        retry_delay_seconds=5.0,
        startup_delay_seconds=1.0,
    )

    assert config.frequency == "344.975M"
    assert config.rtl433_command == ["rtl_433", "-F", "json", "-f", "344.975M"]


def test_reconfigure_bridge_config_accepts_frequency_and_receiver() -> None:
    config = load_bridge_config()

    updated = reconfigure_bridge_config(
        config,
        frequency="915mhz",
        rtl_sdr_device="1",
        receiver_gain="32.8",
        protocol_ids_text="40,41",
    )

    assert updated.frequency == "915M"
    assert updated.rtl_sdr_device == "1"
    assert updated.rtl433_command == [
        "rtl_433",
        "-F",
        "json",
        "-f",
        "915M",
        "-d",
        "1",
        "-g",
        "32.8",
        "-R",
        "40",
        "-R",
        "41",
    ]


def test_parse_frequency_selection_treats_raw_frequency_as_custom() -> None:
    assert parse_frequency_selection("344.975M") == ("custom", "344.975M")


def test_command_is_always_built_from_validated_friendly_fields() -> None:
    config = build_bridge_config(
        http_forward_enabled=True,
        runtime_ingest_url="http://runtime.example/ingest/rtl433",
        radio_band="915mhz",
        forward_timeout_seconds=10.0,
        retry_delay_seconds=5.0,
        startup_delay_seconds=1.0,
    )

    assert config.frequency == "915M"
    assert config.rtl433_command == ["rtl_433", "-F", "json", "-f", "915M"]


def test_custom_frequency_requires_value() -> None:
    try:
        resolve_frequency(radio_band="custom")
    except ValueError as exc:
        assert "CUSTOM_FREQUENCY" in str(exc)
    else:
        raise AssertionError("Expected custom frequency validation error")


def test_parse_protocol_ids_accepts_commas_and_semicolons() -> None:
    assert parse_protocol_ids("40, 41; 42") == ("40", "41", "42")


@pytest.mark.parametrize(
    "name,value",
    [
        ("RADIO_BAND", "-915M"),
        ("RADIO_BAND", "91-5mhz"),
        ("RADIO_BAND", "invalid"),
        ("RTL433_PROTOCOLS", ","),
        ("RTL433_PROTOCOLS", " ; , ; "),
    ],
)
def test_invalid_radio_selection_never_enables_a_receiver(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        load_bridge_config()


def test_blank_protocols_and_friendly_band_are_still_supported():
    assert parse_protocol_ids("  ") == ()
    assert parse_frequency_selection("915-MHz") == ("915mhz", "")
    assert resolve_frequency(radio_band="868_mhz") == "868M"
    assert parse_extra_headers("") == {}


@pytest.mark.parametrize(
    "raw",
    [
        '{"Authorization":"private"',
        '["private"]',
        '"private"',
        "null",
        '{"Authorization":null}',
        '{"Authorization":{"private":true}}',
        '{"Authorization":"private","authorization":"other"}',
    ],
)
def test_service_refuses_malformed_headers_without_disclosing_values(monkeypatch, raw):
    monkeypatch.setenv("BRIDGE_EXTRA_HEADERS_JSON", raw)
    with pytest.raises(ValueError, match="BRIDGE_EXTRA_HEADERS_JSON") as error:
        load_bridge_config()
    assert "private" not in str(error.value)


def test_build_packet_topics_and_envelope() -> None:
    assert build_packets_topic("piphi/sources/rtl433") == "piphi/sources/rtl433/packets"
    assert (
        build_model_packets_topic("piphi/sources/rtl433", "Nexus TH")
        == "piphi/sources/rtl433/models/Nexus_TH/packets"
    )

    envelope = build_packet_envelope(
        {
            "model": "Nexus-TH",
            "id": 42,
            "channel": 1,
        }
    )
    assert envelope["source"] == "rtl433"
    assert envelope["device_hint"]["id"] == "42"


def test_build_packet_envelope_uses_fallback_identity_fields() -> None:
    envelope = build_packet_envelope(
        {
            "model": "WeatherSensor",
            "device_id": "sensor-9",
            "subtype": "A",
        }
    )

    assert envelope["device_hint"]["id"] == "sensor-9"
    assert envelope["device_hint"]["channel"] == "A"


def test_build_model_packets_topic_sanitizes_slashes_and_spaces() -> None:
    assert (
        build_model_packets_topic("piphi/sources/rtl433", "Acurite / 5n1")
        == "piphi/sources/rtl433/models/Acurite___5n1/packets"
    )


def test_build_bridge_config_trims_trailing_slash_from_topic_root() -> None:
    config = build_bridge_config(
        http_forward_enabled=False,
        runtime_ingest_url="http://runtime.example/ingest/rtl433",
        forward_timeout_seconds=10.0,
        retry_delay_seconds=5.0,
        startup_delay_seconds=1.0,
        mqtt_enabled=True,
        mqtt_topic_root="piphi/sources/rtl433///",
    )

    assert config.mqtt_topic_root == "piphi/sources/rtl433"


def test_load_bridge_config_defaults_false_boolean_values(monkeypatch) -> None:
    monkeypatch.setenv("HTTP_FORWARD_ENABLED", "off")
    monkeypatch.setenv("MQTT_ENABLED", "no")

    try:
        load_bridge_config()
    except ValueError as exc:
        assert "Exactly one authoritative forwarding transport" in str(exc)
    else:
        raise AssertionError("Expected a disabled transport configuration to be rejected")


def test_build_packet_envelope_uses_none_when_identity_fields_missing() -> None:
    envelope = build_packet_envelope({"model": "Unknown Sensor"})

    assert envelope["device_hint"]["id"] is None
    assert envelope["device_hint"]["channel"] is None


@pytest.mark.parametrize("frequency", ["19.9M", "1767M", "433.92;rm", "not-a-frequency"])
def test_custom_frequency_rejects_unsafe_or_out_of_range_values(frequency: str) -> None:
    with pytest.raises(ValueError, match="CUSTOM_FREQUENCY"):
        resolve_frequency(radio_band="custom", custom_frequency=frequency)


@pytest.mark.parametrize("selector", ["/dev/bus/usb", "rtl_tcp=host:1234", "32", "serial=x y"])
def test_receiver_selector_is_narrowly_validated(selector: str) -> None:
    with pytest.raises(ValueError, match="RTLSDR_DEVICE"):
        validate_rtlsdr_device(selector)


@pytest.mark.parametrize("gain", ["-1", "61", "nan", "very-high"])
def test_receiver_gain_is_bounded(gain: str) -> None:
    with pytest.raises(ValueError, match="RECEIVER_GAIN"):
        validate_receiver_gain(gain)


def test_protocol_ids_are_numeric_bounded_and_deduplicated() -> None:
    config = build_bridge_config(
        http_forward_enabled=True,
        runtime_ingest_url="http://runtime.test/ingest/rtl433",
        protocol_ids_text="1, 398, 1",
        forward_timeout_seconds=1,
        retry_delay_seconds=1,
        startup_delay_seconds=0,
    )
    assert config.protocol_ids == ("1", "398")

    with pytest.raises(ValueError, match="between 1 and 398"):
        build_bridge_config(
            http_forward_enabled=True,
            runtime_ingest_url="http://runtime.test/ingest/rtl433",
            protocol_ids_text="399",
            forward_timeout_seconds=1,
            retry_delay_seconds=1,
            startup_delay_seconds=0,
        )
