from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from piphi_network_nut.protocol import AsyncNUTClient, NUTAuthenticationError, NUTProtocolError, NUTTLSRequiredError, parse_tokens
from piphi_network_nut.schemas import DeviceConfig
from piphi_network_nut.security import UnsafeAddressError, resolve_and_validate
from fake_upsd import FakeUpsd


class Writer:
    def __init__(self) -> None:
        self.commands: list[str] = []
        self.tls = False
        self.server_hostname: str | None = None
    def write(self, data: bytes) -> None:
        self.commands.append(data.decode().strip())
    async def drain(self) -> None: pass
    async def start_tls(self, _context, *, server_hostname: str) -> None:
        assert server_hostname == "upsd.lan"
        self.server_hostname = server_hostname
        self.tls = True
    def close(self) -> None: pass
    async def wait_closed(self) -> None: pass


def reader_for(*lines: str) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data("".join(line + "\n" for line in lines).encode())
    reader.feed_eof()
    return reader


async def local_resolver(_host: str, _port: int) -> list[str]:
    return ["192.168.1.20"]


@pytest.mark.asyncio
async def test_new_server_starttls_custom_ca_and_multiple_ups(monkeypatch, tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"; ca.write_text("test-ca")
    lines = [
        "OK STARTTLS", "OK", "OK", "BEGIN LIST UPS", 'UPS ups1 "Primary"', 'UPS ups2 "Rack"', "END LIST UPS",
        "BEGIN LIST VAR ups1", 'VAR ups1 ups.status "OL"', "END LIST VAR ups1",
        "BEGIN LIST VAR ups2", 'VAR ups2 battery.charge "88"', "END LIST VAR ups2",
    ]
    reader, writer = reader_for(*lines), Writer()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    seen: dict[str, str] = {}
    class Context: pass
    monkeypatch.setattr("piphi_network_nut.protocol.ssl.create_default_context", lambda *, cafile=None: seen.setdefault("cafile", cafile) or Context())
    config = DeviceConfig(id="nut", host="upsd.lan", username="reader", password="secret", custom_ca_path=str(ca))
    result = await AsyncNUTClient(config, resolver=local_resolver).read()
    assert result.tls_active and set(result.upses) == {"ups1", "ups2"}
    assert seen["cafile"] == str(ca)
    assert writer.commands == ["STARTTLS", 'USERNAME "reader"', 'PASSWORD "secret"', "LIST UPS", "LIST VAR ups1", "LIST VAR ups2"]
    assert not any(command.startswith(("SET", "INSTCMD", "FSD", "LOGIN")) for command in writer.commands)


@pytest.mark.asyncio
async def test_old_server_preferred_anonymous_downgrades_but_required_fails(monkeypatch) -> None:
    async def run(policy: str):
        reader, writer = reader_for("ERR FEATURE-NOT-SUPPORTED", "BEGIN LIST UPS", 'UPS old "Old"', "END LIST UPS", "BEGIN LIST VAR old", 'VAR old ups.status "OB"', "END LIST VAR old"), Writer()
        monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
        return await AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan", tls_policy=policy), resolver=local_resolver).read()
    assert (await run("preferred")).tls_active is False
    with pytest.raises(NUTTLSRequiredError):
        await run("required")


@pytest.mark.asyncio
@pytest.mark.parametrize("response", ["ERR ACCESS-DENIED", "ERR UNKNOWN-COMMAND", "OK TLS-MAYBE", "garbage"])
async def test_preferred_tls_only_downgrades_for_explicit_legacy_responses(monkeypatch, response: str) -> None:
    reader, writer = reader_for(response), Writer()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    with pytest.raises(NUTProtocolError, match="STARTTLS"):
        await AsyncNUTClient(
            DeviceConfig(id="nut", host="upsd.lan", tls_policy="preferred"), resolver=local_resolver
        ).read()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("username_response", "password_response"),
    [("ERR ACCESS-DENIED", None), ("ERR INVALID-USERNAME", None), ("OK", "ERR ACCESS-DENIED")],
)
async def test_tls_auth_failure_matrix(monkeypatch, username_response: str, password_response: str | None) -> None:
    lines = ["OK STARTTLS", username_response]
    if password_response is not None:
        lines.append(password_response)
    reader, writer = reader_for(*lines), Writer()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    monkeypatch.setattr("piphi_network_nut.protocol.ssl.create_default_context", lambda **_kwargs: object())
    with pytest.raises(NUTAuthenticationError):
        await AsyncNUTClient(
            DeviceConfig(id="nut", host="upsd.lan", username="reader", password="wrong"),
            resolver=local_resolver,
        ).read()
    assert writer.tls is True
    assert writer.commands[0] == "STARTTLS"


@pytest.mark.asyncio
async def test_tls_uses_hostname_and_default_trust_when_custom_ca_is_absent(monkeypatch) -> None:
    reader, writer = reader_for(
        "OK STARTTLS", "BEGIN LIST UPS", "END LIST UPS"
    ), Writer()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    seen = []
    monkeypatch.setattr("piphi_network_nut.protocol.ssl.create_default_context", lambda *, cafile=None: seen.append(cafile) or object())
    result = await AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan"), resolver=local_resolver).read()
    assert result.tls_active is True
    assert seen == [None]
    assert writer.server_hostname == "upsd.lan"


@pytest.mark.asyncio
async def test_auth_denial_and_dns_rebinding(monkeypatch) -> None:
    reader, writer = reader_for("OK STARTTLS", "ERR ACCESS-DENIED"), Writer()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    client = AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan", username="reader", password="bad"), resolver=local_resolver)
    with pytest.raises(NUTAuthenticationError):
        await client.read()
    answers = iter([["192.168.1.20"], ["192.168.1.21"]])
    async def changing(_host: str, _port: int) -> list[str]: return next(answers)
    client = AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan", tls_policy="disabled"), resolver=changing)
    reader, writer = reader_for("BEGIN LIST UPS", "END LIST UPS"), Writer()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    await client.read()
    with pytest.raises(NUTProtocolError, match="DNS answer changed"):
        await client.read()


@pytest.mark.asyncio
async def test_ssrf_public_addresses_are_rejected() -> None:
    async def public(_host: str, _port: int) -> list[str]: return ["93.184.216.34"]
    with pytest.raises(UnsafeAddressError):
        await resolve_and_validate("example.com", 3493, public)
    async def metadata(_host: str, _port: int) -> list[str]: return ["169.254.169.254"]
    with pytest.raises(UnsafeAddressError):
        await resolve_and_validate("metadata", 3493, metadata)


def test_protocol_parser_handles_quotes_and_rejects_empty() -> None:
    assert parse_tokens(r'VAR ups ups.alarm "Utility fail \"A\""')[:3] == ["VAR", "ups", "ups.alarm"]
    with pytest.raises(NUTProtocolError):
        parse_tokens("")
    with pytest.raises(NUTProtocolError):
        parse_tokens('VAR ups key "unterminated')


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["SET VAR ups battery.charge 0", "INSTCMD ups load.off", "FSD ups", "LOGIN ups", "VER"])
async def test_outbound_command_allowlist_rejects_every_mutating_or_arbitrary_command(command: str) -> None:
    writer = Writer()
    client = AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan"), resolver=local_resolver)
    with pytest.raises(NUTProtocolError, match="read-only allowlist"):
        await client._send(writer, command)
    assert writer.commands == []


@pytest.mark.asyncio
async def test_malformed_duplicate_and_oversized_responses_fail_closed(monkeypatch) -> None:
    for lines, match in [
        (("BEGIN LIST UPS", 'UPS duplicate "one"', 'UPS duplicate "two"', "END LIST UPS"), "duplicate"),
        (("BEGIN LIST UPS", 'UPS bad "unterminated', "END LIST UPS"), "malformed"),
    ]:
        reader, writer = reader_for(*lines), Writer()
        monkeypatch.setattr(asyncio, "open_connection", lambda *_args, _reader=reader, _writer=writer, **_kwargs: asyncio.sleep(0, result=(_reader, _writer)))
        with pytest.raises(NUTProtocolError, match=match):
            await AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan", tls_policy="disabled"), resolver=local_resolver).read()

    reader = asyncio.StreamReader()
    reader.feed_data(b"x" * 70000 + b"\n")
    reader.feed_eof()
    client = AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan"), resolver=local_resolver)
    with pytest.raises(NUTProtocolError, match="too large"):
        await client._line(reader)


@pytest.mark.asyncio
async def test_real_tcp_fake_upsd_old_variant() -> None:
    server = FakeUpsd({"ups1": {"ups.status": "OL", "battery.charge": "100"}})
    async with server.running() as port:
        result = await AsyncNUTClient(DeviceConfig(id="nut", host="127.0.0.1", port=port, tls_policy="preferred"), timeout=1).read()
    assert result.variables["ups1"]["battery.charge"] == "100"
    assert server.commands == ["STARTTLS", "LIST UPS", "LIST VAR ups1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["stall", "reset"])
@pytest.mark.parametrize("valid", [True, False])
async def test_socket_cleanup_is_bounded_and_preserves_read_outcome(monkeypatch, cleanup: str, valid: bool) -> None:
    class ClosingWriter(Writer):
        def __init__(self) -> None:
            super().__init__()
            self.transport = self
            self.aborted = False

        def abort(self) -> None:
            self.aborted = True

        async def wait_closed(self) -> None:
            if cleanup == "reset":
                raise ConnectionResetError("fixture peer reset during close")
            await asyncio.Event().wait()

    writer = ClosingWriter()
    lines = ("BEGIN LIST UPS", "END LIST UPS") if valid else ("malformed",)
    reader = reader_for(*lines)
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    client = AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan", tls_policy="disabled"), resolver=local_resolver, timeout=0.01)
    if valid:
        assert (await asyncio.wait_for(client.read(), timeout=0.5)).upses == {}
    else:
        with pytest.raises(NUTProtocolError, match="unexpected LIST response"):
            await asyncio.wait_for(client.read(), timeout=0.5)
    assert writer.aborted is True


@pytest.mark.asyncio
async def test_cancellation_during_socket_cleanup_aborts_transport(monkeypatch) -> None:
    closing = asyncio.Event()

    class ClosingWriter(Writer):
        def __init__(self) -> None:
            super().__init__()
            self.transport = self
            self.aborted = False

        def abort(self) -> None:
            self.aborted = True

        async def wait_closed(self) -> None:
            closing.set()
            await asyncio.Event().wait()

    reader, writer = reader_for("BEGIN LIST UPS", "END LIST UPS"), ClosingWriter()
    monkeypatch.setattr(asyncio, "open_connection", lambda *_args, **_kwargs: asyncio.sleep(0, result=(reader, writer)))
    client = AsyncNUTClient(DeviceConfig(id="nut", host="upsd.lan", tls_policy="disabled"), resolver=local_resolver)
    task = asyncio.create_task(client.read())
    await asyncio.wait_for(closing.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert writer.aborted is True
