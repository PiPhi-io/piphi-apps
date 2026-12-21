# piphi_network_spi

PiPhi integration runtime for local SPI environmental sensors.

Protocol fixtures cover these model contracts:

- BME680
- BME280
- BMP280

**Implementation blocked.** The former Linux and FT232H paths selected Blinka defaults rather than exact physical targets. The CLI exits before binding a listener and ASGI startup fails before starting runtime tasks. `PIPHI_ALLOW_MOCK_HARDWARE` cannot enable readings.

The HTTP contract uses `piphi-runtime-kit-python` for runtime auth context, typed config apply/sync, discovery responses, entities, health, diagnostics, and local events.

## Synthetic verification

```bash
pdm run pytest tests/test_blocked_backend.py
```

Only tests inject a synthetic backend. Listener contract tests use Core's `PORT`, falling back to `PIPHI_SPI_PORT` and then `3675`. Managed host networking selects `127.0.0.1`; bridge and standalone select `0.0.0.0`.

## Cleanup

Production startup is blocked. **There is no listening cleanup endpoint.** Core can commit local removal when delivery raises a deferred transport error (502/503/504), then attempt reconciliation. An actual non-200 response from a running handler is a failure, not that deferred path.

In-process tests bypass startup, not authentication. `/deconfigure` accepts Core's `{"config":{"id":"…","config_id":"…","container_id":"…"}}`, a flat ID, or `/deconfigure/{config_id}`. All supplied target IDs must agree. Cleanup requires the internal token (`PIPHI_INTEGRATION_INTERNAL_TOKEN`) and, when provisioned, the matching `X-Container-Id`. Repeated removal and removal-only sync need no sensor access. Health, discovery, setup, state and refresh remain unavailable.

`bus`, `chip_select`, and `baudrate` are rejected caller fields in 0.1.6. Mock identity does not represent a physical bus or chip-select target. Experimental physical helper code remains unreachable until an exact backend is implemented and qualified.

No sensor, board, USB bridge, kernel, architecture, or electrical path is physically qualified. Software fixtures do not establish hardware compatibility.
