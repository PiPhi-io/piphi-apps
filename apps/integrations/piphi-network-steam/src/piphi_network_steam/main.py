from __future__ import annotations

import os

import uvicorn

from .settings import runtime_port


def main() -> None:
    managed_host = (
        os.getenv("PIPHI_RUNTIME_MODE") == "managed"
        and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    )
    uvicorn.run(
        "piphi_network_steam.app:app",
        host="127.0.0.1" if managed_host else "0.0.0.0",  # nosec B104
        port=runtime_port(),
    )


if __name__ == "__main__":
    main()
