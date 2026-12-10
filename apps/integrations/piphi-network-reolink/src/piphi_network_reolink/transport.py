"""App-owned SDK HTTP sessions, pinned independently of camera DNS changes."""

from __future__ import annotations

import ssl
from typing import Any

import aiohttp
from yarl import URL

from .security import SecurityPolicyError


class PinnedHttpSessions:
    """Preserve logical HTTP/TLS identity while the SDK connects to a literal IP.

    The SDK's public session callback and aiohttp's request_class hook avoid
    changing SDK globals, event-loop resolvers or Baichuan internals.
    """

    def __init__(
        self, *, hostname: str, address: str, use_https: bool, port: int, timeout: int
    ) -> None:
        self.hostname = hostname.strip().rstrip(".")
        self.address = address
        self.scheme = "https" if use_https else "http"
        self.port = port
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.context = ssl.create_default_context()
        authority = URL.build(scheme=self.scheme, host=self.hostname, port=port)
        self.authority = authority.raw_authority
        self._sessions: list[aiohttp.ClientSession] = []
        self._closed = False
        policy = self

        class PinnedRequest(aiohttp.ClientRequest):
            def __init__(self, method: str, url: URL, **kwargs: Any) -> None:
                if (
                    url.host != policy.address
                    or url.scheme != policy.scheme
                    or url.port != policy.port
                    or url.user is not None
                    or kwargs.get("proxy") is not None
                ):
                    raise SecurityPolicyError("transport_target_denied")
                headers = dict(kwargs.pop("headers", {}) or {})
                # Never inherit a caller-supplied conflicting Host value.
                headers = {key: value for key, value in headers.items() if key.lower() != "host"}
                headers["Host"] = policy.authority
                kwargs["headers"] = headers
                if url.scheme == "https":
                    kwargs["server_hostname"] = policy.hostname
                    kwargs["ssl"] = policy.context
                super().__init__(method, url, **kwargs)

        self.request_class = PinnedRequest

    def session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise SecurityPolicyError("transport_closed")
        if self._sessions and not self._sessions[-1].closed:
            return self._sessions[-1]
        trace = aiohttp.TraceConfig()

        async def reject_redirect(*_args: Any) -> None:
            raise SecurityPolicyError("transport_redirect_denied")

        async def reject_redirect_response(_session: Any, _context: Any, params: Any) -> None:
            # The SDK disables redirect following, so on_request_redirect alone
            # never sees its 3xx responses. Fail before SDK login fallback.
            if params.response.status in {301, 302, 303, 307, 308}:
                params.response.release()
                raise SecurityPolicyError("transport_redirect_denied")

        async def reject_tls_fallback(_session: Any, _context: Any, params: Any) -> None:
            if isinstance(
                params.exception,
                (
                    aiohttp.ClientConnectorCertificateError,
                    aiohttp.ClientConnectorSSLError,
                    ssl.SSLError,
                ),
            ):
                # Do not let the SDK turn a TLS verification error into a LoginError
                # and try plaintext HTTP or its device-port-enabling fallback.
                raise SecurityPolicyError("tls_verification_failed") from params.exception

        trace.on_request_redirect.append(reject_redirect)
        trace.on_request_end.append(reject_redirect_response)
        trace.on_request_exception.append(reject_tls_fallback)
        session = aiohttp.ClientSession(
            timeout=self.timeout,
            connector=aiohttp.TCPConnector(ssl=self.context),
            request_class=self.request_class,
            trace_configs=[trace],
            trust_env=False,
        )
        self._sessions.append(session)
        return session

    async def close(self) -> None:
        self._closed = True
        for session in self._sessions:
            await session.close()
