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

HTTPS uses the platform trust store and certificate verification remains enabled. Mount a trusted
CA through the platform trust-store mechanism for a private CA. Selecting HTTP is an explicit local
transport choice; the integration does not add an insecure TLS bypass and does not follow a
configured URL or redirect to choose a different host.

Core must supply `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN` at startup.
Only `/health` is public. Other requests require one matching `X-Container-Id` and
`X-PiPhi-Integration-Token` header each. Only inventory scoped to this container is restored.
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
  -e PIPHI_CONTAINER_ID=replace-with-core-container-id \
  ghcr.io/piphi-io/piphi-network-reolink:0.3.1
```

Version 0.3.1 preserves the adapted Home Assistant Bronze software evidence. This is not Home
Assistant certification. Registry qualification
remains unverified until the published hardware matrix is completed; rollout therefore remains
limited beta.
