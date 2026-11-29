from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class FakeUpsd:
    """Deterministic old-server upsd used to exercise real TCP framing."""
    def __init__(self, variables: dict[str, dict[str, str]]) -> None:
        self.variables = variables
        self.commands: list[str] = []
        self.server: asyncio.Server | None = None

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while line := await reader.readline():
            command = line.decode().strip(); self.commands.append(command)
            if command == "STARTTLS": writer.write(b"ERR FEATURE-NOT-SUPPORTED\n")
            elif command == "LIST UPS":
                writer.write(b"BEGIN LIST UPS\n")
                for name in self.variables: writer.write(f'UPS {name} "{name} UPS"\n'.encode())
                writer.write(b"END LIST UPS\n")
            elif command.startswith("LIST VAR "):
                name = command.split()[-1]; writer.write(f"BEGIN LIST VAR {name}\n".encode())
                for key, value in self.variables[name].items(): writer.write(f'VAR {name} {key} "{value}"\n'.encode())
                writer.write(f"END LIST VAR {name}\n".encode())
            else: writer.write(b"ERR UNKNOWN-COMMAND\n")
            await writer.drain()
        writer.close(); await writer.wait_closed()

    @asynccontextmanager
    async def running(self) -> AsyncIterator[int]:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        try:
            yield int(self.server.sockets[0].getsockname()[1])
        finally:
            self.server.close(); await self.server.wait_closed()
