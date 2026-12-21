# Piphi Network Modbus

## Production contract

- `/health` is the only public route. Core authenticates every operational request with its runtime identity.
- Core must provision `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN` before requests or restart recovery. Cleanup also binds the installed UUID (`PIPHI_INTEGRATION_ID`) when provisioned. Only a current authenticated Core inventory can restore devices. A mounted cache is never startup authority.
- For serial transport, provision the same dedicated `PIPHI_MODBUS_SIDECAR_TOKEN` on the parent and sidecar. Keep it separate from both Core runtime tokens and out of device profiles.
- Profiles are monitoring-only unless `writes_enabled` is explicitly true. Writes still resolve only signed profile point/command IDs, enforce type and range limits, and require protocol confirmation plus read-back.
- Production point-based profiles require `profile_sha256` and `profile_signature` (HMAC-SHA256 over the canonical digest). Legacy read-only TCP configurations without points skip this verification.
- For serial profiles, provision the same `PIPHI_MODBUS_PROFILE_TRUST_ANCHOR` on both services, distinct from the Bearer token. The parent signs a separate canonical serial transport digest that the sidecar verifies before opening the bus.
- Runtime journals live under `/var/lib/piphi/modbus`; Core remains authoritative for configuration snapshots and replays them after restart.
- Deconfigure a serial target before replacing it with TCP. If cleanup returns 503, repair journal storage or sidecar access and retry before restarting. A secondary SQLite file protects against primary insertion failures when writable; a total storage outage leaves only an in-process hold. See [cleanup and recovery](docs/contract.md#serial-cleanup-and-recovery).
- All transports are deterministically simulated in tests. This is not physical-device, adapter, electrical-noise, or timing qualification.

PiPhi Modbus runtime for reviewed semantic profiles over local Modbus TCP, UDP,
RTU-over-TCP, certificate-validated TLS, and the authenticated RTU/ASCII
sidecar. Profiles declare exact units, areas, addresses,
types, byte/word order, scaling, bounds, reviewed enums, bit masks, and
writability. The runtime reads
coils, discrete inputs, input registers, and holding registers; exposes typed
entities; and permits only named, bounded writes with protocol confirmation and
read-back.

For TCP, set `host` to a private/local IP (optionally `:port`) or
`.local`/`.lan` name and provide `points`. Compatible adjacent points are read
in one bounded request without crossing unit or data-area boundaries. The
connection is reused, serialized, and re-established once after a failed read.
An unsuccessful block marks only its points unavailable. Modbus TCP is
unencrypted, so use only a trusted local network.

Set `transport` to `udp` for MBAP datagrams or `rtu_over_tcp` for CRC-framed
RTU messages over a persistent TCP stream. Set it to `tls` for
server-authenticated TLS-wrapped Modbus/TCP on port 802; `tls_ca_certificate` is
mandatory and hostname validation uses `tls_server_name` (or the configured
host). This is not full mutual-certificate Modbus Security. TLS never falls
back to clear TCP. Profile reads retry once after transport failure; writes remain single
attempt and always require confirmation plus read-back.

Numeric profiles support signed and unsigned 16-, 32-, and 64-bit integers,
`float16`, `float32`, and `float64`. Profiles may also define bounded ASCII or UTF-8 fixed
strings, reviewed enum labels, and read-only bitfields. All multi-register types
support `ABCD`, `BADC`, `CDAB`, and `DCBA` byte/word policies. Writable numeric
points become number entities, writable enums become selects, and writable
booleans become switches.

Reviewed points may declare exact invalid raw register vectors, decimal
precision, and an explicit out-of-range read policy. Invalid vectors and
non-finite floats become unavailable without replacing the last good value.
The default range policy is also unavailable; `clamp` is accepted only for a
plain numeric point with an explicit minimum or maximum. Writes always reject
out-of-range, over-precision, non-finite, and invalid-sentinel values.

Reviewed profiles may compose those points into light, fan, cover, and climate
entities. Each state role references a stable point ID. Each composite command
references one writable point and either a fixed reviewed value or one named
argument such as brightness, position, mode, fan speed, or temperature. Runtime
callers cannot override the point, unit, address, function, or confirmation
policy.

Polling can be split into reviewed point groups with independent intervals and
priorities. An interval of `0` disables periodic reads while keeping manual
refresh available. The scheduler adds bounded jitter and exponential failure
backoff; TCP and grouped RTU reads support an explicit inter-message delay.
Diagnostics report poll latency and outcomes, stale-point counts, retries,
timeouts, reconnects, queue high-water marks, and per-unit last-success health
without exposing raw frames, credentials, or serial paths.

Profiles may also declare named FC15 commands over ordered contiguous writable
coils. The unit, addresses, values and read-back policy are immutable at
invocation. Steady commands must declare an idempotent policy. Pulses must
declare a non-idempotent policy, bounded duration and fixed reset values; they
are never retried automatically. Pulses require a fixed network address or a
stable `/dev/serial/by-id/` path. Only the original live command can issue
its reset after confirmed assertion. Startup and reconfiguration never send
journaled writes. An unresolved attempt, including a legacy journal entry,
blocks further writes for that config ID and appears as `unresolved_pulse`
in authenticated diagnostics. Preserve the journal and verify the physical
state and target before operator reconciliation. A timeout does not prove
the coils are off.

The original `register_address` plus optional `unit_id` configuration remains
supported for compatibility as a read-only unsigned holding-register entity.

## Managed serial sidecar

The manifest requests automatic installation of the shared
`piphi-modbus-rtu-sidecar` service (`>=0.8.1,<0.9.0`). Keep the service
off host-published ports and grant only the approved stable serial device
path. The default endpoint on the private service network is
`http://piphi-modbus-rtu-sidecar:4212`.

Service installation does not establish a shared Bearer credential or a
profile trust anchor. Verify both before enabling serial transport.
Network configurations do not send work
to the sidecar; the shared service remains idle until an RTU or ASCII profile is
applied. ASCII frames use strict hex decoding, CRLF delimiters, LRC validation,
and the same bounded profile request surface as RTU.

The bundled declarative Widget SDK card displays the raw register value and
offers details/history. A Modbus TCP simulator can serve a documented register
at the configured address for end-to-end testing; the same configuration and
read path work with a real device.

## Run locally

```bash
pdm install -G dev
pdm run uvicorn piphi_network_modbus.main:app --reload --port 4222
pdm run pytest
pdm run python scripts/validate.py
```

The runtime listens on port `4222` by default and exposes the common PiPhi runtime route contract:

- `GET /health`
- `GET /diagnostics`
- `POST /discover`
- `POST /config`
- `POST /config/sync`
- `POST /deconfigure`
- `POST /deconfigure/{config_id}`
- `GET /state`
- `GET /contract`
- `GET /entities`
- `GET /events`
- `POST /events/device/{config_id}/example`
- `POST /telemetry/example`
- `POST /telemetry/device/{config_id}/example`
- `POST /command`

## Capability coverage

`capability-catalog.json` inventories Modbus transports, units, profiles,
coils, discrete inputs, registers, types, diagnostics, polling quality, and a
managed RTU gateway boundary. Each candidate is implemented, planned, or
excluded, and contract tests prevent unsupported register operations from
being advertised.

Semantic profiles, typed FC01/02/03/04 reads, contiguous batching, TCP/TLS/UDP/
RTU-over-TCP/serial RTU/serial ASCII framing, bounded reconnect, and constrained
FC05/06/15/16 writes are implemented. Arbitrary addresses, raw PDUs, broadcasts,
and untrusted profiles remain excluded.

## Manifest

`manifest.json` is a starter manifest. Before publishing, update:

- `image`
- `version`
- capabilities and commands
- config fields and identity fields
- entity metadata

## Docker

```bash
docker build -t ghcr.io/piphi-io/piphi-network-modbus:0.10.1 .
docker run --rm -p 4222:4222 ghcr.io/piphi-io/piphi-network-modbus:0.10.1
```
