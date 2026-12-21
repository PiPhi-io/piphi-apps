from __future__ import annotations

import os

from .app import create_app
from .settings import runtime_port

app = create_app()


def main() -> None:
    import uvicorn

    managed_host = (
        os.getenv("PIPHI_RUNTIME_MODE") == "managed"
        and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    )
    # OAuth callback query strings contain a one-use code and state.
    uvicorn.run(app, host="127.0.0.1" if managed_host else "0.0.0.0", port=runtime_port(), access_log=False)


if __name__ == "__main__":
    main()
