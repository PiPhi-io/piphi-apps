import os

import uvicorn

from . import app

if __name__ == "__main__":
    managed_host = (
        os.getenv("PIPHI_RUNTIME_MODE") == "managed"
        and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    )
    uvicorn.run(
        app,
        host="127.0.0.1" if managed_host else "0.0.0.0",
        port=int(os.getenv("PORT") or 8090),
    )
