from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any


class FakeUpsd:
    """Deterministic read-only upsd used to exercise real TCP framing."""
    def __init__(
        self,
        variables: dict[str, dict[str, str]],
        *,
        descriptions: dict[str, str] | None = None,
        starttls_response: str = "ERR FEATURE-NOT-SUPPORTED",
        line_ending: str = "\n",
        disconnect_after_commands: int | None = None,
    ) -> None:
        self.variables = variables
        self.descriptions = descriptions or {name: f"{name} UPS" for name in variables}
        self.starttls_response = starttls_response
        self.line_ending = line_ending
        self.disconnect_after_commands = disconnect_after_commands
        self.commands: list[str] = []
        self.server: asyncio.Server | None = None

    @classmethod
    def from_fixture(cls, path: Path) -> "FakeUpsd":
        value: dict[str, Any] = json.loads(path.read_text())
        upses = value["upses"]
        return cls(
            {name: ups["variables"] for name, ups in upses.items()},
            descriptions={name: ups["description"] for name, ups in upses.items()},
            starttls_response=value.get("starttls_response", "ERR FEATURE-NOT-SUPPORTED"),
            line_ending="\r\n" if value.get("protocol_variant") == "legacy-crlf" else "\n",
        )

    async def _reply(self, writer: asyncio.StreamWriter, line: str) -> None:
        writer.write((line + self.line_ending).encode())
        await writer.drain()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while line := await reader.readline():
            command = line.decode().strip(); self.commands.append(command)
            if self.disconnect_after_commands is not None and len(self.commands) > self.disconnect_after_commands:
                break
            if command == "STARTTLS": await self._reply(writer, self.starttls_response)
            elif command == "LIST UPS":
                await self._reply(writer, "BEGIN LIST UPS")
                for name in self.variables: await self._reply(writer, f'UPS {name} "{self.descriptions[name]}"')
                await self._reply(writer, "END LIST UPS")
            elif command.startswith("LIST VAR "):
                name = command.split()[-1]; await self._reply(writer, f"BEGIN LIST VAR {name}")
                for key, value in self.variables[name].items():
                    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
                    await self._reply(writer, f'VAR {name} {key} "{escaped}"')
                await self._reply(writer, f"END LIST VAR {name}")
            else: await self._reply(writer, "ERR UNKNOWN-COMMAND")
        writer.close(); await writer.wait_closed()

    @asynccontextmanager
    async def running(self) -> AsyncIterator[int]:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        try:
            yield int(self.server.sockets[0].getsockname()[1])
        finally:
            self.server.close(); await self.server.wait_closed()
