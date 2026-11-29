from __future__ import annotations

import asyncio
import re
import ssl
from dataclasses import dataclass
from typing import Protocol

from .schemas import DeviceConfig
from .security import Resolver, resolve_and_validate, resolve_local_addresses

TOKEN_RE = re.compile(r'"((?:\\.|[^"\\])*)"|([^\s]+)')
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class NUTError(Exception):
    pass


class NUTAuthenticationError(NUTError):
    pass


class NUTTLSRequiredError(NUTError):
    pass


class NUTProtocolError(NUTError):
    pass


@dataclass(frozen=True, slots=True)
class NUTServerSnapshot:
    upses: dict[str, str]
    variables: dict[str, dict[str, str]]
    tls_active: bool


class NUTReader(Protocol):
    async def read(self) -> NUTServerSnapshot: ...
    async def close(self) -> None: ...


def parse_tokens(line: str) -> list[str]:
    tokens: list[str] = []
    for match in TOKEN_RE.finditer(line):
        value = match.group(1) if match.group(1) is not None else match.group(2)
        tokens.append(re.sub(r"\\(.)", r"\1", value))
    if not tokens or "".join(match.group(0) for match in TOKEN_RE.finditer(line)).replace(" ", "") == "":
        raise NUTProtocolError("malformed response")
    return tokens


class AsyncNUTClient:
    """Small, read-only upsd client. It never sends SET, INSTCMD, LOGIN or FSD."""

    def __init__(self, config: DeviceConfig, *, resolver: Resolver = resolve_local_addresses, timeout: float = 5.0) -> None:
        self.config = config
        self.resolver = resolver
        self.timeout = timeout
        self._pinned: tuple[str, ...] | None = None

    async def read(self) -> NUTServerSnapshot:
        current = await resolve_and_validate(self.config.host, self.config.port, self.resolver)
        if self._pinned is None:
            self._pinned = current
        elif current != self._pinned:
            raise NUTProtocolError("DNS answer changed after configuration")
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._pinned[0], self.config.port), timeout=self.timeout
        )
        tls_active = False
        try:
            if self.config.tls_policy != "disabled":
                await self._send(writer, "STARTTLS")
                response = await self._line(reader)
                if response == "OK STARTTLS":
                    context = ssl.create_default_context(cafile=self.config.custom_ca_path)
                    await asyncio.wait_for(
                        writer.start_tls(context, server_hostname=self.config.host), timeout=self.timeout
                    )
                    tls_active = True
                elif self.config.tls_policy == "required":
                    raise NUTTLSRequiredError("upsd did not accept STARTTLS")
            if self.config.username:
                await self._simple(reader, writer, f"USERNAME {self._encode(self.config.username)}")
                await self._simple(reader, writer, f"PASSWORD {self._encode(self.config.password or '')}")
            upses = await self._list(reader, writer, "UPS")
            variables: dict[str, dict[str, str]] = {}
            for ups_name in upses:
                variables[ups_name] = await self._list(reader, writer, f"VAR {self._safe(ups_name)}")
            return NUTServerSnapshot(upses=upses, variables=variables, tls_active=tls_active)
        finally:
            writer.close()
            await writer.wait_closed()

    async def close(self) -> None:
        return None

    @staticmethod
    def _safe(value: str) -> str:
        if not SAFE_NAME.fullmatch(value):
            raise NUTProtocolError("unsafe protocol identifier")
        return value

    @staticmethod
    def _encode(value: str) -> str:
        if not value or any(char in "\r\n\x00" for char in value):
            raise NUTProtocolError("unsafe credential value")
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    async def _simple(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, command: str) -> None:
        await self._send(writer, command)
        response = await self._line(reader)
        if response.startswith("ERR ACCESS-DENIED") or response.startswith("ERR INVALID-"):
            raise NUTAuthenticationError("upsd authentication denied")
        if not response.startswith("OK"):
            raise NUTProtocolError("upsd rejected authentication")

    async def _list(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, subject: str) -> dict[str, str]:
        await self._send(writer, f"LIST {subject}")
        begin = await self._line(reader)
        if begin.startswith("ERR ACCESS-DENIED") or begin.startswith("ERR USERNAME-") or begin.startswith("ERR PASSWORD-"):
            raise NUTAuthenticationError("upsd authentication denied")
        if begin != f"BEGIN LIST {subject}":
            raise NUTProtocolError("unexpected LIST response")
        result: dict[str, str] = {}
        while True:
            line = await self._line(reader)
            if line == f"END LIST {subject}":
                return result
            fields = parse_tokens(line)
            expected = subject.split()[0]
            if not fields or fields[0] != expected:
                raise NUTProtocolError("unexpected LIST item")
            if expected == "UPS" and len(fields) == 3:
                result[fields[1]] = fields[2]
            elif expected == "VAR" and len(fields) == 4 and fields[1] == subject.split()[1]:
                result[fields[2]] = fields[3]
            else:
                raise NUTProtocolError("malformed LIST item")

    async def _send(self, writer: asyncio.StreamWriter, command: str) -> None:
        writer.write((command + "\n").encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout=self.timeout)

    async def _line(self, reader: asyncio.StreamReader) -> str:
        raw = await asyncio.wait_for(reader.readline(), timeout=self.timeout)
        if not raw or len(raw) > 65536:
            raise NUTProtocolError("connection closed or response too large")
        try:
            return raw.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError as exc:
            raise NUTProtocolError("non-text upsd response") from exc
