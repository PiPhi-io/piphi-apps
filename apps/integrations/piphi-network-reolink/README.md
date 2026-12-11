# PiPhi Network Reolink

Local, monitoring-first Reolink camera and NVR integration for PiPhi Network. The runtime uses
[`reolink_aio`](https://github.com/starkillerOG/reolink_aio) for authenticated
device access and represents NVR channels as child camera entities.

This repository is an **integration runtime**, not a sidecar. It owns Reolink
configuration, discovery, entities, state, events, and commands. Authenticated
media URLs are deliberately excluded; live video, snapshots, and recording will
be brokered through PiPhi's shared camera gateway in a later milestone.

## Supported scope

Implemented:

- setup-time connection and credential verification with secret redaction
- transactional reauthentication and reconfiguration
- camera and NVR channel discovery
- stable, privacy-preserving hardware identity and duplicate prevention
- host and channel availability with retained stale inventory
- capability-gated motion/AI/visitor events with bounded push queues, reconnect, and polling fallback
- bounded concurrent polling, retry backoff, and wake-safe battery handling
- secret-free last-good inventory restoration across restart
- read-only explicit refresh
- capability coverage ledger and contract tests

Planned capabilities and deliberate exclusions are recorded in
`capability-catalog.json`.

Supported devices must expose the local API and stable MAC or UID identity. Powered standalone
cameras, powered video doorbells, and NVRs are the software-tested scope. Battery cameras,
dual-lens variants, Home Hub devices, media, and camera controls remain physically unqualified and
are not advertised as complete. No physical camera or NVR qualification is claimed.

## Install and configure

1. Update the Reolink device to current firmware and enable its local HTTP or HTTPS API.
2. Create a dedicated Reolink account. Read-only access is preferred for this monitoring slice.
3. Ensure PiPhi can reach the device on its configured API port (normally 80 or 443). Internet
   access is not required. Only private LAN targets are accepted; URL-shaped, loopback, link-local,
   metadata, multicast, and public targets are rejected.
4. Install **Reolink cameras** from the PiPhi registry, then enter the local address, account,
   optional port/HTTPS setting, display name, and polling interval.
5. Setup succeeds only after credentials, connectivity, and stable hardware identity are verified.

The minimum polling interval is 60 seconds. Devices reporting battery or sleeping capability use
at least 15 minutes between refreshes. PiPhi preserves last-known inventory and marks it stale
during an outage. An authentication failure reports that reauthentication is required.
Marketplace `offline_support` is therefore `partial`: cached inventory remains useful offline,
while fresh camera state still requires local device reachability.

### Destination pinning and TLS

All DNS answers must pass the LAN policy before setup. The adapter then supplies
one validated IPv4 literal to the pinned `reolink-aio==0.23.1` SDK, covering HTTP,
Baichuan TCP/UDP, push and reconnect without a second hostname lookup. The
configured hostname stays unchanged in configuration and is used for the HTTP
Host header and TLS SNI/certificate hostname checks. The pin lasts for that
client's lifetime; creating a replacement client validates DNS again. Identity
checks still reject a different physical camera/NVR.

The SDK's unverified default HTTPS session is not used. An app-owned aiohttp
session uses a default verified SSL context through the SDK's public session
callback. It rejects destination/port changes, proxies, redirects and scheme
changes; an SDK request cannot disable verification. Certificate failures do
not enter the SDK's device-port-opening or plaintext fallback path. No SDK/global
SSL context, resolver, event loop or host trust store is modified.

The pinned SDK's public logout can skip a currently unauthenticated Baichuan
connection even when an earlier login succeeded. After public logout/unsubscribe,
one version-guarded, teardown-only adapter closes that existing connection; it never replaces a
connection, changes its destination or initiates login. A different SDK version
is rejected before setup and must be reviewed before upgrading the dependency.
Failed/cancelled TCP and UDP setup and cancelled push subscription have offline
cleanup regressions. Cancellation remains cancellation even if cleanup fails;
connection details and credentials are not included in cleanup logs.
Teardown does not trust historical login success: a logout followed by a
cancelled re-login still closes the replacement connection, and repeated closure
is idempotent.

**Compatibility change:** omitted `use_https` now means verified HTTPS on port
443, not automatic protocol/port discovery. A configured port remains explicit.
An HTTP-only device must set `use_https=false` (default port 80); that is an
unencrypted local-network choice, not HTTPS qualification. Self-signed cameras
need an operator-managed trusted CA and a matching certificate identity. A
container may mount its CA and set `SSL_CERT_FILE`; never disable verification,
install the public test fixture into host trust, or silently fall back to HTTP.

Dual-stack names prefer an already validated IPv4 answer. IPv4-mapped addresses
are canonicalized. IPv6-only targets fail before SDK creation with
`ipv6_transport_unsupported`: this SDK formats IPv6 HTTP URLs without brackets
and its UDP path uses `AF_INET`. This slice does not claim IPv6 interoperability,
live camera/model qualification, media delivery or desktop service admission.

`test_dns_answer_change_cannot_escape_validated_camera_target` is now a passing
requirement, not xfail. Transport fixtures exercise TCP/UDP destinations, actual
loopback TLS trust/hostname rejection, no TLS fallback, redirect rejection,
session recreation and failure/cancellation cleanup. The committed TLS key is a
deliberately public fixture for an ephemeral loopback server, never a credential.

The container must receive `PIPHI_INTEGRATION_INTERNAL_TOKEN`; every route except `/health`
fails closed without it. `PIPHI_ALLOW_UNAUTHENTICATED=true` is for isolated development only.
It is honored only when `PIPHI_ENV=development` is also set.

## Automations

- **Trigger — Reolink connection configured:** fires after a verified configuration is committed.
- **Condition — Connection state is:** checks the non-stale `connected` state.
- **Action — Refresh cameras:** performs one read-only refresh for exactly one configured host.

Refresh does not change camera settings. Availability events establish a baseline, deduplicate
outages, and report a single restored transition after recovery.

## Remove

Remove the integration from PiPhi's **Settings → Integrations** page. PiPhi deconfigures every
host, logs out active Reolink sessions, and removes the runtime container. If uninstalling
manually, stop the container and remove the `piphi-network-reolink-data` volume after confirming
you no longer need its local action ledger. Removing the integration does not change the Reolink
account or device settings.

## Troubleshooting

- **Invalid authentication:** verify the dedicated account and re-enter credentials.
- **Privacy mode / firmware required:** disable privacy mode or update firmware, then retry.
- **Cannot connect:** confirm local routing, API enablement, port, and HTTP/HTTPS selection.
- **Already configured / identity mismatch:** update the existing entry rather than adding the
  same hardware again; replacement hardware must be configured as a new device.

Share `/diagnostics` output when requesting support. It omits host addresses, usernames, config
IDs, hardware identifiers, and credentials.

## Development

```bash
pdm install -G dev
pdm run pytest
pdm run ruff check src tests
pdm run python scripts/validate.py
pdm run uvicorn piphi_network_reolink.main:app --reload --port 4225
```

The runtime exposes the common PiPhi endpoints including `/health`, `/config`,
`/config/sync`, `/entities`, `/state`, `/events`, and `/command`.

Credentials remain only in the runtime's private configuration object and are excluded from
entity state, telemetry, events, logs, and diagnostics.

## Container

```bash
docker build -t ghcr.io/piphi-io/piphi-network-reolink:0.3.1 .
docker run --rm --read-only --cap-drop=ALL --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
  --tmpfs /app/data:rw,nosuid,nodev,noexec,size=16m,uid=65532,gid=65532,mode=0700 \
  -p 4225:4225 \
  -e PIPHI_INTEGRATION_INTERNAL_TOKEN=replace-me \
  ghcr.io/piphi-io/piphi-network-reolink:0.3.1
```

Version 0.3.1 preserves the adapted Home Assistant Bronze software evidence. This is not Home
Assistant certification. Registry qualification
remains unverified until the published hardware matrix is completed; rollout therefore remains
limited beta.
