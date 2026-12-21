from __future__ import annotations

import os

import uvicorn

from .app import app


def main() -> None:
    managed_host = (
        os.getenv("PIPHI_RUNTIME_MODE") == "managed"
        and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    )
    port = int(os.getenv("PORT", "3090"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be between 1 and 65535")
    uvicorn.run(app, host="127.0.0.1" if managed_host else "0.0.0.0", port=port)


if __name__ == "__main__":
    main()
