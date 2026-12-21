import json

import httpx
import pytest
from click import BadParameter
from click.testing import CliRunner

from piphi_rtl433_bridge.cli import (
    _config_to_dict,
    _parse_header_pairs,
    _ping_runtime,
    _validate_extra_headers_json,
    main,
)
from piphi_rtl433_bridge.config import build_bridge_config


@pytest.mark.parametrize(
    "args", [["run"], ["run", "--dry-run"], ["print-config"], ["ping-runtime"]]
)
def test_legacy_simulation_rejected_before_cli_effects(monkeypatch, args):
    def forbidden(*args, **kwargs):
        pytest.fail("attempted radio or runtime access")

    monkeypatch.setattr("piphi_rtl433_bridge.cli.Rtl433Bridge", forbidden)
    monkeypatch.setattr("piphi_rtl433_bridge.cli._ping_runtime", forbidden)
    result = CliRunner().invoke(main, args, env={"RTL433_SIMULATION_MODE": "true"})
    assert result.exit_code == 2
    assert "RTL433_SIMULATION_MODE" in result.output


@pytest.mark.parametrize("command", ["run", "ping-runtime", "print-config"])
@pytest.mark.parametrize("state", ['{"simulation_mode":false}', "{", '{"frequency":"invalid"}'])
def test_cli_rejects_bad_state_before_io(monkeypatch, tmp_path, command, state):
    path = tmp_path / "radio.json"
    path.write_text(state)

    def forbidden(*args, **kwargs):
        pytest.fail("attempted radio or runtime access")

    monkeypatch.setattr("piphi_rtl433_bridge.cli.Rtl433Bridge", forbidden)
    monkeypatch.setattr("piphi_rtl433_bridge.cli._ping_runtime", forbidden)
    result = CliRunner().invoke(main, [command], env={"PIPHI_RTL433_STATE_PATH": str(path)})
    assert result.exit_code == 2
    assert "state" in result.output


@pytest.mark.parametrize("command", ["run", "ping-runtime"])
def test_cli_restores_state_and_forwards_token_to_configured_runtime(
    monkeypatch, tmp_path, command
):
    path = tmp_path / "radio.json"
    path.write_text('{"frequency":"915M"}')
    captured = []

    async def run(bridge):
        captured.append(bridge.config)

    async def ping(config):
        captured.append(config)
        return {"reachable": True}

    monkeypatch.setattr("piphi_rtl433_bridge.cli.Rtl433Bridge.run_forever", run)
    monkeypatch.setattr("piphi_rtl433_bridge.cli._ping_runtime", ping)
    url = "https://runtime.test/ingest/rtl433"
    result = CliRunner().invoke(
        main,
        [command],
        env={
            "PIPHI_RTL433_STATE_PATH": str(path),
            "RUNTIME_INGEST_URL": url,
            "RTL433_INGEST_TOKEN": "private-token",
        },
    )
    assert result.exit_code == 0
    assert captured[0].frequency == "915M"
    assert captured[0].runtime_ingest_url == url
    assert captured[0].extra_headers == {"X-PiPhi-Bridge-Token": "private-token"}
    assert "private-token" not in result.output


@pytest.mark.parametrize(
    "env",
    [
        {"RTL433_INGEST_TOKEN": "private-token"},
        {"BRIDGE_EXTRA_HEADERS_JSON": '{"Authorization":"private-token"}'},
    ],
)
@pytest.mark.parametrize("url", ["https://other.test/ingest/rtl433", "https://runtime.test/other"])
def test_cli_cannot_redirect_ambient_credentials(monkeypatch, env, url):
    monkeypatch.setattr("piphi_rtl433_bridge.cli._ping_runtime", lambda _: pytest.fail("ping"))
    result = CliRunner().invoke(
        main,
        ["ping-runtime", "--runtime-ingest-url", url],
        env={**env, "RUNTIME_INGEST_URL": "https://runtime.test/ingest/rtl433"},
    )
    assert result.exit_code == 2
    assert "private-token" not in result.output


@pytest.mark.parametrize(
    "option,value", [("--mqtt-hostname", "other.test"), ("--mqtt-port", "1884")]
)
def test_cli_cannot_redirect_broker_password(option, value):
    result = CliRunner().invoke(
        main,
        ["run", "--dry-run", "--mqtt-enabled", "--no-http-forward-enabled", option, value],
        env={"MQTT_PASSWORD": "private-password"},
    )
    assert result.exit_code == 2
    assert "private-password" not in result.output


@pytest.mark.parametrize("args", [["print-config"], ["run", "--dry-run"]])
def test_diagnostics_omit_all_credentials(args):
    result = CliRunner().invoke(
        main,
        [*args, "--header", "X-Other=private-header"],
        env={
            "RTL433_INGEST_TOKEN": "private-token",
            "BRIDGE_EXTRA_HEADERS_JSON": '{"Authorization":"private-json"}',
            "MQTT_PASSWORD": "private-password",
        },
    )
    assert result.exit_code == 0
    assert "private-" not in result.output
    assert "extra_headers" not in json.loads(result.output)


@pytest.mark.parametrize(
    "args",
    [
        ["--header", "private-value"],
        ["--header", "=private-value"],
        ["--runtime-ingest-url", "https://user:private-value@runtime.test/ingest/rtl433"],
        ["--runtime-ingest-url", "https://runtime.test/ingest/rtl433?token=private-value"],
        ["--header", "Host=private-value"],
    ],
)
def test_invalid_credentials_and_destinations_are_not_echoed(args):
    result = CliRunner().invoke(main, ["print-config", *args], env={"RTL433_INGEST_TOKEN": "token"})
    assert result.exit_code == 2
    assert "private-value" not in result.output


def test_print_config_supports_repeatable_header_option() -> None:
    runner = CliRunner()

    result = runner.invoke(
        main,
        [
            "print-config",
            "--runtime-ingest-url",
            "http://runtime.test/ingest/rtl433",
            "--header",
            "X-One=1",
            "--header",
            "X-Two=2",
        ],
    )

    assert result.exit_code == 0
    assert json.loads(result.output)["extra_header_count"] == 2


def test_run_dry_run_prints_resolved_config() -> None:
    runner = CliRunner()

    result = runner.invoke(
        main,
        [
            "run",
            "--dry-run",
            "--radio-band",
            "868mhz",
        ],
    )

    assert result.exit_code == 0
    assert '"rtl433_command": [' in result.output


def test_print_config_shows_friendly_radio_preset_command() -> None:
    runner = CliRunner()

    result = runner.invoke(
        main,
        [
            "print-config",
            "--radio-band",
            "915mhz",
            "--rtl-sdr-device",
            "1",
            "--receiver-gain",
            "32.8",
            "--rtl433-protocols",
            "40,41",
        ],
    )

    assert result.exit_code == 0
    assert '"radio_band": "915mhz"' in result.output
    assert '"frequency": "915M"' in result.output
    assert '"-R"' in result.output


def test_invalid_header_pair_returns_error() -> None:
    runner = CliRunner()

    result = runner.invoke(main, ["print-config", "--header", "missing-separator"])

    assert result.exit_code != 0
    assert "KEY=VALUE" in result.output


def test_empty_header_key_returns_error() -> None:
    runner = CliRunner()

    result = runner.invoke(main, ["print-config", "--header", "=value"])

    assert result.exit_code != 0
    assert "missing a key" in result.output


def test_invalid_extra_headers_json_returns_error() -> None:
    runner = CliRunner()

    result = runner.invoke(
        main,
        ["print-config", "--extra-headers-json", "{bad-json"],
    )

    assert result.exit_code != 0
    assert "Invalid JSON" in result.output


def test_ping_runtime_success_returns_zero_exit(monkeypatch) -> None:
    runner = CliRunner()

    async def fake_ping_runtime(_config):
        return {
            "reachable": True,
            "status_code": 200,
            "runtime_ingest_url": "http://runtime.test/ingest/rtl433",
        }

    monkeypatch.setattr("piphi_rtl433_bridge.cli._ping_runtime", fake_ping_runtime)

    result = runner.invoke(main, ["ping-runtime"])

    assert result.exit_code == 0
    assert '"reachable": true' in result.output


def test_ping_runtime_failure_returns_non_zero_exit(monkeypatch) -> None:
    runner = CliRunner()

    async def fake_ping_runtime(_config):
        return {
            "reachable": False,
            "error": "connection refused",
            "runtime_ingest_url": "http://runtime.test/ingest/rtl433",
        }

    monkeypatch.setattr("piphi_rtl433_bridge.cli._ping_runtime", fake_ping_runtime)

    result = runner.invoke(main, ["ping-runtime"])

    assert result.exit_code == 1
    assert '"reachable": false' in result.output


def test_ping_runtime_disabled_returns_non_zero_exit() -> None:
    runner = CliRunner()

    result = runner.invoke(main, ["ping-runtime", "--no-http-forward-enabled"])

    assert result.exit_code == 2
    assert "Exactly one authoritative forwarding transport" in result.output


def test_parse_header_pairs_allows_equals_in_value() -> None:
    assert _parse_header_pairs(("Authorization=Bearer=token",)) == {"Authorization": "Bearer=token"}


def test_validate_extra_headers_json_rejects_non_object() -> None:
    with pytest.raises(BadParameter, match="must be a JSON object"):
        _validate_extra_headers_json('["bad"]')


def test_config_to_dict_omits_sensitive_mqtt_password() -> None:
    config = build_bridge_config(
        http_forward_enabled=False,
        runtime_ingest_url="http://runtime.test/ingest/rtl433",
        forward_timeout_seconds=1.0,
        retry_delay_seconds=1.0,
        startup_delay_seconds=0.0,
        mqtt_enabled=True,
        mqtt_password="secret",
        mqtt_client_id="bridge-1",
    )

    payload = _config_to_dict(config)

    assert payload["mqtt_client_id"] == "bridge-1"
    assert "mqtt_password" not in payload


@pytest.mark.anyio
async def test_ping_runtime_returns_failure_on_transport_error(monkeypatch) -> None:
    config = build_bridge_config(
        http_forward_enabled=True,
        runtime_ingest_url="http://runtime.test/ingest/rtl433",
        forward_timeout_seconds=1.0,
        retry_delay_seconds=1.0,
        startup_delay_seconds=0.0,
    )

    class FailingAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers):
            raise httpx.ConnectError("private-token", request=httpx.Request("GET", url))

    monkeypatch.setattr(
        "piphi_rtl433_bridge.cli.httpx.AsyncClient", lambda **kw: FailingAsyncClient()
    )

    result = await _ping_runtime(config)

    assert result["reachable"] is False
    assert "private-token" not in str(result)
    assert result["error"] == "ConnectError"


@pytest.mark.anyio
async def test_ping_runtime_success_passes_headers(monkeypatch) -> None:
    config = build_bridge_config(
        http_forward_enabled=True,
        runtime_ingest_url="http://runtime.test/ingest/rtl433",
        forward_timeout_seconds=1.0,
        retry_delay_seconds=1.0,
        startup_delay_seconds=0.0,
        extra_headers={"X-Test": "1"},
    )
    captured: dict[str, object] = {}

    class SuccessAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers):
            captured["url"] = url
            captured["headers"] = headers
            return type("Response", (), {"status_code": 204})()

    monkeypatch.setattr(
        "piphi_rtl433_bridge.cli.httpx.AsyncClient", lambda **kw: SuccessAsyncClient()
    )

    result = await _ping_runtime(config)

    assert result["reachable"] is True
    assert captured == {
        "url": "http://runtime.test/ingest/rtl433",
        "headers": {"X-Test": "1"},
    }
