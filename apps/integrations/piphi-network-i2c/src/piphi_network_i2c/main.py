from __future__ import annotations

import multiprocessing
import os

import uvicorn

from . import sensors


def runtime_port() -> int:
    return int(os.getenv("PORT", os.getenv("PIPHI_I2C_PORT", "3674")))


def main() -> None:
    multiprocessing.freeze_support()
    sensors.require_backend()
    managed_host = os.getenv("PIPHI_RUNTIME_MODE") == "managed" and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    host = "127.0.0.1" if managed_host else "0.0.0.0"
    uvicorn.run("piphi_network_i2c.app:create_app", factory=True, host=host, port=runtime_port())


if __name__ == "__main__":
    main()
