# PiPhi Network Bambu Lab

Draft, read-only Bambu printer monitor for explicitly enabled LAN Developer Mode. It subscribes to the printer's MQTT reports on port 8883 and exposes print status, progress, remaining minutes, layers, and nozzle/bed temperatures. It includes a compact read-only Widget SDK 0.5.1 dashboard widget. No print-control commands, cloud login, camera feed, or automatic printer discovery are implemented.

This integration has automated contract and parser tests, but has **not** been validated against a physical Bambu printer. It remains draft and is not promoted to stable.

## Restart and recovery

On managed startup, the printer connects only after an authenticated Core
configuration read for the installed integration and container. A mounted
configuration is not a fallback. If Core is unavailable or denies the read,
the helper waits for a later authenticated configuration sync.

After a managed database restore, **Recovery required** means Core cannot
verify the helper's action history. Keep the original helper volume intact.
Starting with an empty SQLite file cannot recover prior command outcomes.
For a repeated refresh key, the helper checks the saved configuration ID and
any requested device ID before returning a cached success. A replay is a
record of an earlier request, not evidence of a new printer connection.

## Before configuring

1. Review [Bambu's third-party integration and Developer Mode notice](https://forum.bambulab.com/t/updates-and-third-party-integration-with-bambu-connect/137408/). Enable Developer Mode yourself on a supported printer; PiPhi will never enable it remotely.
2. Obtain the printer's private-LAN IPv4 address, serial number, model, and LAN access code from the printer. The UI requires an explicit acknowledgement of Developer Mode. The software-supported matrix is A1, A1 mini, P1P, P1S, X1, X1 Carbon, and X1E; every model/firmware combination remains physically unqualified until separate hardware evidence exists.
3. Configure only a trusted local network. The runtime rejects public IP addresses, verifies the TLS chain against Bambu's CA, and checks that the certificate identifies the configured printer serial **before** MQTT sends the access code. The bundled CA comes from [OpenBambuAPI's published Bambu CA bundle](https://github.com/Doridian/OpenBambuAPI/blob/main/examples/ca_cert.pem), SHA-256 `168852cde67cd9c7648de5f95b46f7b950d1627966d2da6a968fd9ef9d034910`.

The access code is represented as a secret and held only in the active configuration/session; recursive redaction protects diagnostic-shaped values, while registry entries, `/state`, events, and telemetry never include it. Job names, filenames, and other private report fields are not retained. On disconnect, the state keeps the last good monitoring values with `stale=true`, classifies the connection failure, and deduplicates unavailable/restored transitions.

Only `GET /health` is public. Core provisions `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`. Send each once as `X-Container-Id` and `X-PiPhi-Integration-Token`, respectively. `PIPHI_ALLOW_UNAUTHENTICATED` does not bypass these checks.

## Run and verify

```bash
pdm install -G dev
pdm run pytest
pdm run python scripts/validate.py
npm --prefix widgets/print-status ci
npm --prefix widgets/print-status run build
npm --prefix widgets/print-status test
npm --prefix widgets/print-status run validate
npm --prefix widgets/print-status run conformance
docker build -t piphi-network-bambu-lab:local .
docker run --read-only --tmpfs /tmp:rw,noexec,nosuid --mount type=volume,dst=/var/lib/piphi -e PIPHI_INTEGRATION_INTERNAL_TOKEN=replace-me -p 4203:4203 piphi-network-bambu-lab:local
```

Start the runtime with `pdm run uvicorn piphi_network_bambu_lab.main:app --port 4203`. Use `examples/config.json` as a template for a private configuration. A masked code is valid only for the same active printer serial and LAN address. Supply a fresh code when the address changes. `/discover` deliberately returns no fabricated devices.

Use the IDs returned by `/entities` for refresh. Initial connections, reconnects and commands share a five-minute limit per printer within the running process, in line with the [OpenBambuAPI MQTT reference](https://github.com/Doridian/OpenBambuAPI/blob/main/mqtt.md). Delta reports arrive through the subscription. See the [runtime contract](docs/contract.md) for authentication and refresh receipts.

For printer-free Core tests, use the generic lab contract fixture. For driver tests, use the injected MQTT peer in `tests/conftest.py`. The Bambu lab profile is retired. Remove obsolete simulated configurations in Core before syncing: a single invalid entry rejects the whole batch. An existing `simulation_mode: false` is accepted only with a complete printer configuration.

`capability-catalog.json` distinguishes implemented read-only fields from planned model-specific state and controls. Do not promote or publish this draft until a real X/P/A-series printer and Core widget loading have been tested.
