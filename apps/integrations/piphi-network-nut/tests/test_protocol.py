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
    def write(self, data: bytes) -> None:
        self.commands.append(data.decode().strip())
    async def drain(self) -> None: pass
    async def start_tls(self, _context, *, server_hostname: str) -> None:
        assert server_hostname == "upsd.lan"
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
    assert parse_tokens(r'VAR ups ups.alarm "Utility fail \\"A\\""')[:3] == ["VAR", "ups", "ups.alarm"]
    with pytest.raises(NUTProtocolError):
        parse_tokens("")


@pytest.mark.asyncio
async def test_real_tcp_fake_upsd_old_variant() -> None:
    server = FakeUpsd({"ups1": {"ups.status": "OL", "battery.charge": "100"}})
    async with server.running() as port:
        result = await AsyncNUTClient(DeviceConfig(id="nut", host="127.0.0.1", port=port, tls_policy="preferred"), timeout=1).read()
    assert result.variables["ups1"]["battery.charge"] == "100"
    assert server.commands == ["STARTTLS", "LIST UPS", "LIST VAR ups1"]
