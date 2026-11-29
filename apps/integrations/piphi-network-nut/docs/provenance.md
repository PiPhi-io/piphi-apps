# Provenance

Reviewed on 2026-11-29 at immutable revisions:

- Home Assistant Core NUT integration and tests: `home-assistant/core@caed1d35c8939e89e5a4431cb4e0efb5429eefca` (`homeassistant/components/nut`, `tests/components/nut`). Adapted setup/auth error separation, one-device-per-UPS modeling, `(null)` normalization, status/alarm update coverage, diagnostics redaction, availability, and unload cleanup. Mutating HA buttons/switches were deliberately not adapted.
- Network UPS Tools: `networkupstools/nut@61b83b6352541191b1693f6661546252b54ec9b7`; official Network Protocol chapter and `nut-names` variable appendix. The client sends only `STARTTLS`, optional `USERNAME`/`PASSWORD`, `LIST UPS`, and `LIST VAR`.
- aionut: `bdraco/aionut@070329c0c9749187ae58cb2ab8dac0dce4442ee1`; release 4.3.4 (Apache-2.0). It is maintained and used by HA, but does not expose STARTTLS/custom-CA controls, so it was evaluated but not used at runtime.
- `pynut2` 2.1.2 (2016) and `nut2` 2.1.1 (2019) were rejected as old synchronous clients.
- Scaffold: pinned `@piphi-network/cli@0.6.0`, generated with scaffold 0.4.0 after `--dry-run --print-tree`; no nested workflow was generated.

NUT names and unknown values remain vendor-opaque unless explicitly mapped in `capability-catalog.json`.
