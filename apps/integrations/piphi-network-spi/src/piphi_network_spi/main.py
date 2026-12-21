from __future__ import annotations

import multiprocessing
import os

import uvicorn

from . import sensors


def runtime_port() -> int:
    return int(os.getenv("PORT", os.getenv("PIPHI_SPI_PORT", "3675")))


def main() -> None:
    multiprocessing.freeze_support()
    sensors.require_backend()
    managed_host = os.getenv("PIPHI_RUNTIME_MODE") == "managed" and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    host = "127.0.0.1" if managed_host else "0.0.0.0"
    uvicorn.run("piphi_network_spi.app:create_app", factory=True, host=host, port=runtime_port())


if __name__ == "__main__":
    main()
