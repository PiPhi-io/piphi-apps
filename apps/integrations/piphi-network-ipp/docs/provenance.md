# Provenance

## Scaffold

- Requested npm package: `@piphi-network/cli@0.6.0`
- npm integrity: `sha512-PQ5cKQXRENKmKq6WYLcHTzO/XiKmOvOtuK22YiMlcNzOGeWByBxjh7O3OQRThdGGcmO/bpUAEw6V9MVuqTc81w==`
- npm `gitHead`: `cf0860e42bc1992b457b5d280f9574c42205b4b4`
- Generator-reported scaffold version: `0.4.0`
- CLI `--version` output: `0.5.0` (reported upstream as a version-provenance defect)
- Source base: `PiPhi-io/piphi-apps@484ff1ffaa7257796a5b22eff0846e396f152d4d`

The exact actual-scaffold command was:

```text
npx --yes @piphi-network/cli@0.6.0 create piphi-network-ipp --language python --kind integration --preset sensor-device --domain local-device --python-manager pdm --onboarding discovery --out-dir apps/integrations/piphi-network-ipp --image ghcr.io/piphi-io/piphi-network-ipp:0.1.0
```

It was preceded by the same command with `--dry-run --print-tree`. No nested workflow flags were used.

## Contract research

- Home Assistant Core: `caed1d35c8939e89e5a4431cb4e0efb5429eefca`
- `aioipp`: `21aadac45b494c978578c6c26cc80e97823aa719`; v0.20.0 PyPI SHA-256 `354f26e972f1a3c019c9e31973a2f47be7b9d90f8b21ecd6ba22e694bbc510f9`
- IPP Everywhere v1.1 PDF SHA-256: `e321c77b6dfa3e649eda4d53942b46208e4f5f2326d9aac670250cf77ad98e5e`
- IPP/2.0 Fourth Edition PDF SHA-256: `2fbe4e474f4391b2997a2f66c1f3783ce456dd2028696217d683479047acc04c`

HA patterns adapted for PiPhi include fixtures, config/discovery flow, UUID identity, optional entity creation, availability, malformed response classification, diagnostics, reconfigure, and unload. HA framework internals were not copied.

The anonymized raw response fixtures under `tests/fixtures/ipp/` are adapted from
the pinned Home Assistant IPP fixture shape or are synthetic edge cases. They are
parsed by `aioipp` rather than treated as pre-normalized PiPhi state.
