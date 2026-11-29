from __future__ import annotations

import json

import pytest
from hypothesis import given, strategies as st

from piphi_network_ipp.security import REDACTED, SecurityPolicyError, parse_printer_uri, redact, validate_local_target


@pytest.mark.parametrize("uri", ["http://printer/", "ipps://user:pass@printer.local/ipp/print", "ipp://printer.local/ipp/print?target=x", "file:///etc/passwd"])
def test_uri_policy_rejects_unsafe_shapes(uri: str) -> None:
    with pytest.raises(SecurityPolicyError):
        parse_printer_uri(uri)


def test_ssrf_policy_rejects_public_link_local_loopback_and_mixed_dns() -> None:
    def resolver(*_args, **_kwargs):
        return [(2, 1, 6, "", ("192.168.1.20", 0)), (2, 1, 6, "", ("8.8.8.8", 0))]
    with pytest.raises(SecurityPolicyError):
        validate_local_target("printer.example", resolver=resolver)
    for address in ("127.0.0.1", "169.254.169.254", "8.8.8.8", "224.0.0.1"):
        with pytest.raises(SecurityPolicyError):
            validate_local_target(address)
    assert validate_local_target("127.0.0.1", allow_loopback=True) == ("127.0.0.1",)


@given(st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=30), lambda child: st.lists(child, max_size=3) | st.dictionaries(st.text(min_size=1, max_size=12), child, max_size=3), max_leaves=15))
def test_recursive_redaction_never_retains_secret(value) -> None:
    payload = {"password": "canary", "nested": [value, {"authorization": "Bearer canary", "safe": "kept"}], "message": "token=canary"}
    rendered = json.dumps(redact(payload, secrets=("canary",)))
    assert "canary" not in rendered
    assert REDACTED in rendered


def test_ipps_policy_has_no_insecure_fallback() -> None:
    normalized, *_ = parse_printer_uri("ipps://printer.local:631/ipp/print")
    assert normalized.startswith("ipps://")
