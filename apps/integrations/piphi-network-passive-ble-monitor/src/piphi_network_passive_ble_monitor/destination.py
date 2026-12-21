"""Rules shared by config admission and the credential-bearing HTTP client."""
import os
import re
import secrets
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import SecretStr

if TYPE_CHECKING:
    from .schemas import DeviceConfig


class CredentialConflict(HTTPException):
    def __init__(self) -> None:
        super().__init__(409, "new credentials required for changed gateway destination")


def check_destinations(configs: Iterable["DeviceConfig"]) -> None:
    """Compare active and proposed credentials together, independent of config IDs."""
    destinations: dict[SecretStr, tuple] = {}
    for config in configs:
        url = urlsplit(str(config.gateway_url))
        port = url.port or (443 if url.scheme == "https" else 80)
        target = (url.scheme, url.hostname, port, url.path.rstrip("/"))
        for secret in (config.gateway_token, config.bind_key):
            if secret is not None and destinations.setdefault(secret, target) != target:
                raise CredentialConflict()


def gateway_url(value: str) -> str:
    # Validate the raw authority before a URL library can normalize it (e.g. 127.1).
    if not isinstance(value, str) or re.search(r"[^!-~]|[\\?#]", value):
        raise ValueError("invalid gateway URL")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("invalid gateway URL") from None
    if not re.fullmatch(r"(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?", parsed.netloc) or port == 0:
        raise ValueError("invalid gateway authority")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("gateway_url must use HTTPS (HTTP is allowed only for loopback)")
    return value.rstrip("/")


def check_capability(token: str) -> None:
    core = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "")
    if (
        not re.fullmatch(r"[!-~]{16,256}", token) or "," in token
        or secrets.compare_digest(token.encode(), core.encode())
    ):
        raise ValueError("invalid gateway capability")
