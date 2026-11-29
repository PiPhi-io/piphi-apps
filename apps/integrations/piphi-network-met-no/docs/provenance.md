# Provenance

- Scaffold command: `npx --yes @piphi-network/cli@0.6.0 create piphi-network-met-no --language python --kind integration --preset cloud-polling-api --domain cloud-api --python-manager pdm --onboarding manual --out-dir apps/integrations/piphi-network-met-no --image ghcr.io/piphi-io/piphi-network-met-no:0.1.0`
- Required dry-run with `--dry-run --print-tree` completed before generation: 35 files, scaffold `0.4.0`.
- No package-local workflow was generated; CI and releases use the monorepo workflows.
- Home Assistant Core reference: `home-assistant/core@caed1d35c8939e89e5a4431cb4e0efb5429eefca`, `homeassistant/components/met` and `tests/components/met`.
- HA-maintained client reference: `Danielhiversen/pyMetno@205f93adf2f29fe0354bc4fca432e3d3ee67f1c2` (`0.14.0`).
- Provider documentation reviewed 2026-11-29: Locationforecast 2.0 documentation, data model, Terms of Service (revision 2026-11-05), and licensing policy.
- Hardening and release tooling validated with the released `@piphi-network/cli@0.6.1`; the historical scaffold command above remains unchanged as provenance.
- Deterministic provider compatibility evidence is recorded in `tests/fixtures/locationforecast-complete.json`, `tests/fixtures/locationforecast-schema-matrix.json`, and `tests/fixtures/timezone-interval-matrix.json`. These fixtures are synthetic and do not constitute live-provider qualification.

Adaptations retain coordinate/elevation identity, config/reconfigure lifecycle, normalized current/hourly/daily forecasts, cache validators, stale recovery, and redacted diagnostics. Public API use differs from HA's dedicated endpoint: this integration enforces the globally safe three-hour repeated-request floor, honors later `Expires`/`Retry-After`, sends an identifying User-Agent, truncates coordinates to four decimals, and attributes MET Norway under CC BY 4.0.
