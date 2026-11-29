# Package audit ledger

**Source baseline:** `216c1a141bbea34c6afdfa32fc3db7e82e8b9017`

**Registry baseline:** `f283d57fca903aa3e22aa682db2609de893281ae`

**Audit cutoff:** 2026-11-28

This is the package-by-package decision ledger. Exact source folders, versions,
release refs, images/digests, governance, and comparator URLs are machine-readable
in [`inventory.json`](inventory.json). Detailed historical comparisons linked by
that inventory remain evidence, but current source outranks stale prose.

Priority meanings: **P0** blocks safe publication or general use; **P1** is
required for a defensible supported product; **P2** is demand-driven breadth.
“Bounded” means a real, deliberately narrow vertical slice—not feature parity.

| Package | Current implementation | Priority | Principal current gap / next outcome |
|---|---|---:|---|
| `official-usb-gps-integration` | Bounded NMEA parser | P1 | Add fail-closed runtime auth, stable USB identity, unplug/replug and stale/no-fix semantics, privacy-safe diagnostics, and receiver fixtures. |
| `piphi-network-433mhz` | Bounded receive-only rtl_433 slice | P0 | Correct SNR/RSSI and identity semantics; add per-device expiry, receiver/LWT health, MQTT TLS, uniform auth, and attributed RF fixtures. |
| `airthings-consumer-cloud-api` | Real official cloud adapter | P1 | Software lifecycle hardening completed for `0.1.10`: guided transactional credential repair, fail-closed runtime auth, bounded quota retry, stable identity, stale/last-good recovery and removal semantics, mounted-snapshot restoration, privacy-safe diagnostics, and exact-image qualification. Live account/device qualification remains unverified. |
| `piphi-network-android-tv` | Real Remote v2 + bounded ADB slice | P0 | Require fail-closed control-plane auth for pairing/actions; then qualify reconnect, identity change, firmware/device cohorts, and rollback. |
| `aqara-open-api` | Real signed cloud adapter | P0 | Remove unsupported Bronze claim until `quality-scale.yaml` evidence exists; improve delegated auth/account modeling and qualify high-impact profile-derived controls. |
| `atmotube-pro-ble` | Real narrow direct-BLE reader | P0 | Repair the declared binary artifact/release path, opaque identity/privacy, restart recovery, shared-gateway strategy, and physical qualification. |
| `awair-element-local-api` | Real local air-quality adapter | P1 | Tighten discovery identity and redirect/host policy; add runtime auth, transactional address changes, stale/recovery tests, and hardware evidence. |
| `piphi-network-bacnet` | Bounded read-only Kaiterra BACnet/IP slice | P0 in remediation | Version 0.1.1 adds fail-closed auth, connect-before-save, transactional replacement, stale-last-good recovery/backoff, transition dedupe, and locked hardened image build. Restart rehydration and physical evidence remain. |
| `piphi-network-bambu-lab` | Real read-only LAN print-status slice | P1 | Preserve the safe narrow scope; add classified freshness/reconnect behavior, explicit model matrix, fail-closed auth, and physical qualification. |
| `piphi-network-bermuda-presence` | Real gateway-backed presence inference | P1 | Add runtime auth, rotating/private-address workflow, calibration/topology diagnostics, scale tests, and physical room-transition evidence. |
| `piphi-network-daikin-onecta` | Nonfunctional scaffold | P0 | Stop synthetic connectivity/demo claims; implement supported OAuth, explicit account/device identity, quota-aware state/recovery, then one bounded HVAC action. |
| `piphi-network-dyson` | Nonfunctional scaffold | P0 | Withdraw from functional distribution; choose an owned client architecture and implement credential bootstrap, local transport, state/recovery, and a model-qualified safe slice. |
| `piphi-network-eufy-security` | Retired; monorepo package removed | Closed locally; external governance pending | The unsupported scaffold and quarantine runtime were removed on 2026-11-29. Do not restore without a provider-issued agreement, documented read-only Security API/SDK contract, regional/tenant/station identity model, resolved package license, and new governance review. External registry delisting and standalone repository archival remain separate actions. |
| `piphi-network-huawei-solar` | Real two-register read-only Modbus slice | P0 | Add route auth, host/port/unit identity, per-endpoint serialization, bounded retry, restart restore, stale state, DNS/IP enforcement, and truthful energy semantics. |
| `piphi-network-i2c` | Deliberately mock-only runtime | P0 | Add runtime auth and make mock-only status unmistakable in catalog UX; physical support requires exact device/GID grants, identity, serialization, hotplug, and qualification. |
| `piphi-network-kaiterra-api` | Real official cloud polling slice | P1 | Add runtime auth, query-key log scrubbing evidence, provider quota/Retry-After behavior, guided reauth, privacy policy for motion, and real-device fixtures. |
| `piphi-network-kia-hyundai-connect` | Nonfunctional scaffold | P0 governance | Stop synthetic availability. Product/legal approval is required before any unofficial owner-service adapter; if approved, start with one read-only brand/region cohort. |
| `piphi-network-knx` | Strong bounded KNX tunnel slice | P1 | Add Core-backed restart state and physical interface evidence; expand DPT/entity/security breadth only from qualified demand. |
| `piphi-network-matter-integration` | Real but On/Off-only parent projection | P1 | Declare compatible sidecar install/network/token contract, project more negotiated sidecar capabilities, sanitize errors, and reconcile physical-evidence docs. |
| `piphi-network-midea-ac-lan` | Real AC climate/control slice | P0 | Secret-type token/key, authenticate all management/action routes, make reauth/reconfigure transactional, prove identity/address recovery, and qualify exact models. |
| `piphi-network-mikrotik-router` | Real read-only RouterOS 7 monitoring slice | P0 | Add runtime auth and Core-backed restart restoration; then expand only from least-privilege profiles and physical RouterBOARD/CHR evidence. |
| `piphi-network-modbus` | Strong multi-transport profile-bound read/write slice | P1 | Narrow serial grants, trust-anchor profiles, improve block scheduling and diagnostics/repair UX, align sidecar docs, and add physical TCP/RTU/ASCII evidence. |
| `piphi-network-nord-pool` | Real interval-aware public market data | P0 governance | Obtain written redistribution/endpoint approval or migrate to the licensed API; then add fuller schedules/statistics/reconfigure UX and full CI. |
| `piphi-network-octopus-energy` | Real narrow public tariff reader | P1 | Keep public-price scope explicit; add supported standing-charge/multi-register/gas/export breadth only deliberately, plus quality evidence and release canary. |
| `piphi-network-openepaperlink` | Real AP aggregate-count slice | P1 | Add route auth, AP trust/SSRF/proxy controls, tag lifecycle and recovery; per-tag rendering/control is later product breadth. |
| `piphi-network-passive-ble-monitor` | Strong bounded BTHome gateway consumer | P0 | Add fail-closed runtime auth; then encrypted bindkeys, wider measurements/events, sleepy-device behavior, and hardware fixture evidence. |
| `piphi-network-pfsense` | Real profile-bound monitoring and bounded actions | P0 | Authenticate every route and restore config on restart; then qualify pfREST/CE/Plus/CARP matrices and postcondition/audit behavior. |
| `piphi-network-plex` | Real browse/search server slice | P0 | Add route auth, secret token boundary, strict SSRF/redirect/TLS policy, reauth/server-address recovery, push/session semantics, and full release evidence. |
| `piphi-network-reolink` | Hardened released local camera/NVR monitor; deterministic qualification only | P1 physical qualification | Immutable multi-arch `0.3.1` is published and the beta registry points to its exact digest with 1% rollout, active lifecycle, Bronze tier, and unverified qualification unchanged. Stable hardware/channel identity, secret-free inventory persistence, capability-gated push/poll fallback, bounded queues, stale/recovery behavior, transactional auth repair, SSRF/TLS/redaction controls, and read-only `refresh` are covered. Qualification used network-disabled synthetic fixtures; a physical powered-camera, doorbell, NVR, and battery model matrix remains outstanding. |
| `piphi-network-sense` | Hardened released account adapter; deterministic qualification only | P1 physical qualification | Immutable multi-arch `0.2.1` is published and the stable registry now points to its exact digest with rollout, lifecycle, tier, and unverified qualification unchanged. Qualification used network-disabled fake account/transport fixtures; a provider-authorized live-account/model matrix remains outstanding. |
| `piphi-network-solaredge` | Supported V2 Site Access OAuth slice with deterministic multi-site identity, optional inventory, interval power, daily statistics, stale/recovery state, and release-contract evidence | P2 qualification | Complete an authorized live-site consent/payload qualification without changing Bronze, stable/100%, active lifecycle, or unverified qualification until immutable evidence supports it. |
| `piphi-network-sonoff-lan` | Real narrow plaintext DIY monitor | P0 | Add runtime auth and DNS-rebinding controls; preserve trusted-LAN/read-only labeling, then add identity/address recovery and model evidence. |
| `piphi-network-spi` | Deliberately mock-only runtime | P0 | Add runtime auth and truthful mock-only catalog UX; physical support requires one exact spidev grant, chip identity, bus policy, hotplug and qualification. |
| `piphi-network-steam` | Real account/library summary | P0 | Add runtime auth, prevent plaintext key retention, minimize diagnostics/persona activity, and add rate-limit/backoff/reauth behavior before release migration. |
| `piphi-network-tapo-cameras` | Nonfunctional scaffold | P0 | Remove fake discovery/entity/connectivity/refresh and premature camera/media claims; implement local auth/discovery/model state before a separately secured brokered-media lifecycle. |
| `piphi-network-tesla-ev` | Hardened released Fleet account adapter; deterministic qualification only | P1 live qualification | Immutable multi-arch `0.3.0` is published and the stable registry points to its exact digest with rollout, lifecycle, Bronze tier, and unverified qualification unchanged. OAuth/PKCE, rotating refresh, account/vehicle identity, privacy, durable budgets, stale recovery, restart safety, cached reads, and confirmed bounded wake are covered. Qualification used a network-disabled Fleet/OAuth simulator; a provider-authorized live-account/vehicle matrix remains outstanding. |
| `lg-thinq-connect-api` | Hardened released official-SDK account adapter; deterministic qualification only | P1 live qualification | Immutable multi-arch `0.1.16` is published and the stable registry points to its exact digest with rollout, lifecycle, Bronze tier, and unverified qualification unchanged. Account selection and stable identity, transactional PAT repair/reconfigure, quota backoff, stale/last-good recovery, MQTT fallback/reconciliation, privacy-safe diagnostics, restart restoration, and fail-closed route auth are covered. Consequential writes remain simulator-only with certified mappings, preconditions, and readback; all profile-derived live writes fail closed. A provider-authorized live account, country/entitlement, quota, MQTT, and appliance model/region matrix remains outstanding. |
| `tp-link-kasa-local-api` | Real broad local Kasa adapter | P0 | Secret-type credentials, uniform runtime auth, transactional connect-before-replace, and profile/model-qualified actions; remove generic unsafe/reboot surfaces from ordinary use. |
| `piphi-network-tuya` | Real LAN adapter with unsafe inferred writes removed | P1 | Populate model-certified mappings, complete local-key recovery, constrain raw DPS diagnostics/overrides, add runtime auth, and migrate from legacy release discipline. |
| `piphi-network-washdata` | Nonfunctional scaffold | P0 | Stop synthetic availability; implement source-entity binding, persistent cycle state/migrations, detection/learning semantics, recovery and deterministic fixtures. |
| `piphi-network-waste-collection` | Hardened released provider-independent manual schedules | Complete | Immutable multi-arch `0.2.0` is published and the draft registry points to its exact digest with 0% rollout, active lifecycle, unrated tier, and unverified qualification unchanged. Stable streams cover weekly, fortnightly, monthly, one-off, skip/reschedule, rollover, DST, next/previous boundaries, transactional reconfigure, persistence/migrations, removal, stale manual-source health, redaction, bounded tasks, fail-closed auth, and non-root read-only operation. No municipality lookup, scraping, provider sync, or calendar import is implemented or implied. |
| `piphi-network-weatherxm` | Real adapter to unsupported mobile-account API | P0 governance | Migrate to documented WeatherXM Pro API or remain explicitly unsupported/experimental; add token lifecycle, conservative cadence, privacy and release evidence. |
| `piphi-network-xiaomi-home` (removed) | Removed from the portfolio on 2026-11-28 | Closed | Xiaomi's official Home Assistant integration license does not authorize a separate PiPhi application or web service. Do not reintroduce without written Xiaomi authorization for a dedicated OAuth/API client and an official supported surface. No release or registry promotion was performed. |
| `piphi-network-zigbee` | Real parent integration over hardened Zigbee2MQTT sidecar | P0 | Authenticate parent routes, restore subscriptions/config on restart, model endpoints separately, and reconcile publish/bridge/device outcomes plus permit-close cleanup. |
| `piphi-network-zwave` | Real parent integration over Z-Wave JS sidecar | P0 | Include full hashed Home ID/controller identity, restore state after restart, declare sidecar dependency/network/token contract, and reconcile node replacement/removal. |
| `piphi-android-adb-sidecar` | Strong narrow authenticated ADB transport | P1 | Add Android 11+ pairing/mDNS, reproducibly pinned platform tools, healthcheck, restart/auth-revocation tests and physical-device matrix. |
| `piphi-ble-gateway-sidecar` | Strong bounded queue/privacy logic | P0 | Make Linux packaging executable: explicit BlueZ/D-Bus mediation, persistent key/checkpoint volume, locked non-root read-only image, dependency-aware readiness, and artifact qualification. |
| `piphi.service.matter-sidecar` | Strong authenticated Matter controller alpha | P0 install contract | Declare stable managed storage/backup identity and parent dependency; sanitize backend errors and qualify exact releases, Thread, arm64, and required device profiles. |
| `piphi-modbus-rtu-sidecar` | Strong serialized profile-bound serial worker | P1 | Reconcile public manifest with real serial/profile contract, make readiness bus-aware, narrow device mapping, add strict quality gates and physical noise/timing evidence. |
| `piphi.service.mqtt-broker` | Hardened authenticated Mosquitto service | P1 | Add managed identity revoke/disconnect lifecycle, backup/restore/disk procedures, `$SYS` observability, pinned build input, vulnerability policy and exact-image qualification. |
| `piphi-network-llm-vision` | Nonfunctional unauthenticated scaffold | P0 | Withdraw or make non-installable; then implement authenticated brokered media references, one provider, bounded/cancellable jobs, consent/retention and typed results. |
| `piphi.service.zigbee2mqtt-sidecar` | Strong coordinator/backup/fencing helper | P1 | Add custom CA/mTLS, endpoint/composite expose fidelity, bridge-aware readiness, remote-coordinator caveats, and exact 0.1.26 artifact qualification. |
| `piphi.service.rtl433-bridge` | Real bounded rtl_433 transport helper | P1 | Add MQTT TLS/LWT/idempotency, independent reconnect, log redaction, truthful health, selected-device mapping, and exact-image/hardware tests. |
| `piphi-zwave-js-sidecar` | Real authenticated Z-Wave JS transport | P0 install contract | Establish parent auto-install/network/token compatibility, narrow serial device access, then implement safe commissioning/NVM backup and physical controller/security qualification. |

## Portfolio release/governance ledger

- **29 packages** use full CI; their baseline registry digests had both-platform
  SBOMs and cryptographically verified provenance at the audit cutoff (28 from
  `PiPhi-io/piphi-apps`, Reolink from its PiPhi-owned external repository).
- **24 packages** remain `legacy-static`; central monorepo publication refuses
  them. Twenty-three legacy OCI packages declare future GHCR targets while the
  live registry still references Docker Hub.
- **23 in-scope packages** have no registry image digest. Eight of those are
  stable/100% OCI listings; Atmotube is stable/100% with no immutable artifact.
- Source/registry versions drift for Atmotube, Awair, LLM Vision, and Midea.
- All 53 active packages remain qualification `unverified`; publication and rollout
  state must be preserved unless a separate governance decision approves change.
