# SolarEdge parity and inventory evidence

Evidence date: 2026-11-28.

| Surface | PiPhi evidence | Qualification boundary |
| --- | --- | --- |
| OAuth setup, callback, refresh rotation, revocation | `oauth.py`, `test_oauth.py`, `test_hardening.py` | Provider-shaped simulator only |
| Site selection and duplicates | Callback `site_id`, transactional service duplicate guard | One provider approval per site; no invented account ID |
| Multi-site and equipment identity | Site ID identity plus namespaced hash of site/type/serial | Inventory requires optional `DEVICE_DATA` |
| Interval power/time zone/source interval | V2 contract fixture and `test_solaredge_client.py` | Synthetic documented shapes, no accuracy claim |
| Daily counter/statistics/dedup | `statistics.py`, source fingerprint persistence, property/restart tests | Longer period totals excluded pending qualification |
| Outages, partial failures, auth/rate errors, recovery | `test_service.py`, `test_hardening.py`, `test_solaredge_client.py` | Failure injection, not provider availability evidence |
| PiPhi route auth/persistence/tasks/removal | `runtime_auth.py`, `persistence.py`, service lifecycle tests | Core install smoke remains release-image qualification |
| Container/release contract | Dockerfile, managed release workflow, exact-digest scripts/tests | Published digest recorded only after release |
| Home Assistant IQS philosophy | `quality-scale.yaml`, `test_quality_scale.py` | No HA certification or quality-tier claim |

The package deliberately improves on conventional happy-path integration tests
with transport failure injection, controlled clocks, state replay protection,
bounded pagination/tasks, and property tests for redaction, identity, and
counter-reset invariants. The simulator/live boundary is explicit and
marketplace qualification remains unverified.
