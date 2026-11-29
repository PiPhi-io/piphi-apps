# LG ThinQ Connect parity ledger

Authority: official `thinqconnect==1.0.14` SDK/API. Home Assistant LG ThinQ is
used only as a comparator for config-flow, coordinator, entity, MQTT fallback,
and IQS testing patterns.

| Surface | Status | Executable evidence | Qualification |
|---|---|---|---|
| PAT/country validation and repair | implemented | `tests/test_app.py` | deterministic |
| Explicit account and device selection | implemented | `tests/test_hardening.py` | deterministic |
| Duplicate account/device rejection | implemented | `tests/test_hardening.py` | deterministic |
| Stable account/client/device identity | implemented | `tests/test_hardening.py` | property tested |
| Transactional reauth/reconfigure | implemented | `tests/test_app.py`, `tests/test_hardening.py` | deterministic |
| Fail-closed first refresh | implemented | `tests/test_app.py` | deterministic |
| Removal/unload/task cleanup | implemented | `tests/test_app.py` | deterministic |
| MQTT degradation/reconnect/reconcile | implemented | `tests/test_push.py` | fake transport |
| Quota backoff, stale and last-good state | implemented | `tests/test_hardening.py` | controlled clock |
| Core snapshot restart restoration | implemented | `src/piphi_network_thinqconnect/lib/lifespan.py` | simulator release gate |
| Recursive secret/PII redaction | implemented | `tests/test_app.py`, `tests/test_hardening.py` | property tested |
| Account-level runtime model | implemented | `GET /accounts`, `tests/test_hardening.py` | deterministic |
| Consequential appliance writes | simulator-only | `src/piphi_network_thinqconnect/lib/control_policy.py` | unverified |
| Live model/region appliance matrix | not performed | `QUALIFICATION.md` | unverified |

No governance, publication, rollout, lifecycle, quality-tier, or qualification
promotion is implied by this ledger.
