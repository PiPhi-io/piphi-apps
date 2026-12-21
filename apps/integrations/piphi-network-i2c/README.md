# piphi_network_i2c

PiPhi integration runtime for an I2C environmental-sensor contract.

**Implementation blocked.** No physical I2C backend is available. The CLI exits before binding a listener and ASGI startup fails before starting runtime tasks. `PIPHI_ALLOW_MOCK_HARDWARE` cannot enable readings.

Test-only sensor shapes:

- BME680
- BME280
- BMP280
- Generic I2C address discovery

The package requests no host devices. `linux_i2c`, MCP2221A, FT232H, and every other physical backend are rejected before preflight or I/O.

The HTTP contract uses `piphi-runtime-kit-python` for runtime auth context, typed config apply/sync, discovery responses, entities, health, diagnostics, and local events.

Experimental physical driver code may remain in the source for future work, but it is unreachable through the 0.1.6 configuration, discovery, and command contracts. No raw-register endpoint, forced I2C takeover, kernel-driver unbind, or generic write API is exposed.

## Synthetic verification

```bash
pdm run pytest tests/test_blocked_backend.py
```

Only tests inject a synthetic backend. Listener contract tests use Core's `PORT`, falling back to `PIPHI_I2C_PORT` and then `3674`. Managed host networking selects `127.0.0.1`; bridge and standalone select `0.0.0.0`.

## Container

The release target is `ghcr.io/piphi-io/i2c-integration:0.1.6`. It runs as a non-root user, drops all capabilities, enables no-new-privileges, and requests no host device mapping or supplementary groups.

## Cleanup

Production startup is blocked. **There is no listening cleanup endpoint.** Core can commit local removal when delivery raises a deferred transport error (502/503/504), then attempt reconciliation. An actual non-200 response from a running handler is a failure, not that deferred path.

In-process tests bypass startup, not authentication. `/deconfigure` accepts Core's `{"config":{"id":"…","config_id":"…","container_id":"…"}}`, a flat ID, or `/deconfigure/{config_id}`. All supplied target IDs must agree. Cleanup requires the internal token (`PIPHI_INTEGRATION_INTERNAL_TOKEN`) and, when provisioned, the matching `X-Container-Id`. Repeated removal and removal-only sync need no sensor access. Health, discovery, setup, state and refresh remain unavailable.

Physical I2C is not deployable or qualified in this release. Core must first implement a governed dynamic supplementary device GID mechanism for an exact device mapping; app-local `group_add` or `device_gid` fields are unsupported and are not used. See `docs/software-qualification.md`.
