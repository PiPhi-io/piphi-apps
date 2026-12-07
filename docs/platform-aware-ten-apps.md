# Platform-aware ten-app follow-up

The approved scope is **Docker-first mixed delivery**, not an executable quota.
Use the existing Linux OCI path for this batch's source fixes. A native desktop
runtime can be a managed Python/Node process; a frozen executable is optional.
No EXEs, native profiles, platform support promotions or new desktop service/
driver provisioning are part of this slice.

## Backend direction

Every integration below retains its current deployment declarations and statuses.
Recommendations do not grant execution or establish hardware/account qualification.
Linux parents use their existing Docker path first; desktop choices depend on
networking, operator requirements and independently owned companion services.

| App | Windows/macOS direction and conditions | Implemented slice |
| --- | --- | --- |
| Android TV | Native host is the architectural target; Docker is an alternative with verified TV and companion routing. | Separate trusted companion endpoint policy from TV targets; explicitly configured authenticated loopback, checked/pinned DNS, no redirects or environment proxy inheritance. |
| Bambu Lab | Either for explicit-host LAN MQTT; native is the advisory target, Docker is viable with verified routing. | Reserve/reject printer identity before MQTT startup; staged-session cancellation cleanup. |
| Bermuda Presence | HTTP consumer can use either backend; native is the advisory desktop target. BLE gateway/radio is independent. | Exact parsed loopback URL checks and age rejection before presence transitions, including delayed non-replayed observations. |
| KNX | Prefer native interface/tunnel ownership; Docker needs actual tunnel return-path evidence, not assumed multicast parity. | Ignore retired session callbacks; identical configuration replay retains the tunnel and feedback. |
| Modbus | Network parent can use either; serial companion requires independent native adapter/service ownership on desktop. | Clean up a failed network-to-serial candidate while preserving the prior configuration. |
| Reolink | Either for selected-host monitoring; native is the advisory target. No media runtime is implied. | Reject replacement hardware identity, publish stale/offline last-good state and preserve push processing/recovery. |
| Sonoff LAN | Docker-first when an approved Linux-container engine and selected-host routing already exist; native is a Docker-free/routing alternative. | Recover DNS failures; stream bounded decoded responses within a whole-read deadline. |
| Tuya | Native preferred for direct LAN/discovery; Docker is viable for configured unicast targets. | Reject invalid status before candidate replacement; retain replacement polling-task tracking. |
| Zigbee | Parent backend is independent of Zigbee2MQTT/coordinator and MQTT. Local serial ownership requires a separate decision. | Create the fresh Linux image state directory with private runtime-user ownership. |
| Z-Wave | Parent can use either; controller Node service, selected serial device and durable keys/NVM need their own native desktop delivery. | Pin controller identity before snapshots/commands; restore valid persisted configuration through companion outages. |

Sonoff's Docker-first desktop recommendation is a proposed delivery direction,
not a silent rewrite of the existing advisory native preference. macOS execution
is not enabled by any recommendation above. A fully local managed macOS Zigbee
chain remains blocked by companion prerequisites; desktop Z-Wave and serial
controller delivery likewise remain separate work.

## Source checks and evidence boundaries

Focused fixture regressions were observed failing before the fixes. Parent
rechecks cover Android TV 40, Bambu 36, Bermuda 45, KNX 3, Modbus 10,
Reolink 3 plus one strict expected failure, Sonoff 38, Tuya 73 and Z-Wave 31
passing tests. Z-Wave's parent recheck used the retained locked Linux environment
with `--network none`. These are selected checks, not an aggregate
full-suite/platform claim.

The source agents' full app results in their local environments were:

- Android TV: 99 passed, 3 unchanged Windows failures (two POSIX permissions,
  one unavailable symlink privilege).
- Bambu Lab: 36 passed.
- Bermuda Presence: 65 passed, one unchanged Windows POSIX permission failure.
- KNX: 78 passed, 3 skipped, one unchanged Windows POSIX permission failure.
- Modbus: 84 passed.
- Reolink: 43 passed, one strict expected failure for unresolved DNS pinning.
- Sonoff LAN: 38 passed.
- Tuya: 73 passed using fresh disposable state.
- Zigbee: 40 passed, one skipped opt-in Docker test, one unchanged Windows
  POSIX permission failure.
- Z-Wave: 31 passed in Linux containers with networking disabled, after correcting
  transient missing controller identity during driver restart. An unavailable
  identity retains the known pin and retries; a valid different identity remains
  quarantined until explicit reconfiguration. Commands fail closed while identity
  is unavailable.

Windows failures were not suppressed, permissions relaxed or coverage thresholds
lowered. Existing unrelated lint/format debt remains distinct from passing
changed-file checks. Ordinary PR CI supplies Linux app tests and OCI build
results separately; local fixtures are not live-device or desktop qualification.

### Zigbee image regression

One baseline and one fixed Linux-amd64 image were built locally. The baseline
failed actual non-root persistence with `PermissionError`; the fixed image
passed save/reload with UID/GID 10001, state directory mode 0700 and file 0600.
The parent reran that fixed-image check successfully. Test containers used
`--network=none`, read-only root, no capabilities and fresh uniquely named
volumes; only those disposable volumes were removed.

Retained fixed image:
`sha256:6c006e58ff8f4a8857c2c81543d58f51145cb8f0884fb772b68683659ab1a440`.
Exact local commands and both image IDs are retained under
`%LOCALAPPDATA%/Temp/opencode/platform10-results/zigbee/evidence.md`.
This does not exercise Zigbee hardware, the companion/MQTT chain or arm64.
Existing user volumes are not automatically repaired or taken over.

## Explicit remaining blockers

- **Reolink secure transport was unqualified in this batch's source snapshot.** The pinned SDK separately
  resolves Baichuan TCP/UDP hostnames, so validated DNS answers are not pinned
  across all connections. Its default HTTPS connector disables certificate
  verification. This slice fixes identity/recovery but does not fix those
  pre-existing transport gaps; the DNS regression is strict xfail, not waived
  security evidence. Hostname support, SDK pin and TLS settings were unchanged
  by that batch. Later source corrections and their compatibility requirements
  are documented in the current [Reolink README](../apps/integrations/piphi-network-reolink/README.md#destination-pinning-and-tls);
  this historical batch evidence is not retroactive transport qualification.
- **KNX non-identical same-endpoint changes still need a spare tunnel slot.**
  Only identical replay avoids reconnection. Secure/routing transports remain
  unsupported; there is no new handover/rollback or key-import contract.
- **Android TV and Modbus conditional companion provisioning is deferred.**
  Required shared dependencies stay declared. Native serial COM/macOS adapter
  admission and ADB host-server ownership need coordinated contracts.
- **No broad protocol/model claims:** Bambu remains read-only with Developer Mode
  consent and printer certificate identity checks; Sonoff remains single-channel
  plaintext DIY on a trusted local network; Tuya's certification registry stays
  empty and consequential writes stay gated.
- Native desktop private state/ACLs, service lifecycle, driver/adapter ownership,
  Intel/Apple Silicon dependencies and normal admission require target-specific
  work. Bambu native widget resources are not delivered by this slice.

No live Core, account/provider, printer/camera/TV, ADB, BLE/radio, serial
controller or equipment operations were performed. No signing, release,
registry promotion, Core/Chief change, host trust/policy change or merge is
authorized by this source preparation.
