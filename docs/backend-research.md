# Evidence-informed backend recommendations

Reviewed 2026-12-02 against Apps `5123f3466c88d467157effd49c7efc6f2f0c4894`.
All **58 integration/service packages** have Linux, Windows and macOS
recommendations, upstream references, alternatives, uncertainty and implementation
plans. Widgets are not independent runtimes.

## What “recommended” means

This is a contextual engineering choice, **not a measured universal best**:

- Linux network daemons generally retain the existing isolated, reproducible
  container stack. Native deployment remains possible, with host dependency
  management and process isolation costs.
- Desktop network clients generally favor host processes: no Linux VM solely
  for a small HTTP/MQTT client, and fewer multicast/interface boundaries.
  This trades VM isolation for per-OS packaging, signing and lifecycle work.
- Hardware owners favor native exact-device access, including on Linux, where
  this avoids additional container device/udev or D-Bus delegation. Containers
  can still be valid after scoped device/network access is qualified.
- Full multi-component stacks can still favor containers. Wyze stays Docker on
  every OS. The unfinished LLM broker stays Docker, with optional model engines
  independently owned; it does not imply Metal/CUDA or select a provider.

Architectural totals: Linux **50 Docker / 8 native**, Windows **55 native /
3 Docker**, macOS **56 native / 2 Docker**. These are not compatibility totals.
Current runtime eligibility is unchanged. Exactly **34 existing Windows
candidate preferences** change Docker to native; Linux execution preferences
remain unchanged. Six native Linux targets and the native Windows rtl_433
target have no declared executable backend and retain their operational
Docker preference. Nine legacy proxy paths remain unmigrated.

## Research changes that matter

- **Mosquitto:** upstream offers supported Windows binaries and macOS/Linux
  installation paths. TLS/ACL state does not inherently require Docker.
  Prefer native desktops; package the broker, OpenSSL and PiPhi generator.
- **Zigbee2MQTT:** upstream explicitly documents Windows COM-port installation.
  Native macOS is an inference from Node/serial portability, not an upstream
  supported-installation claim. Package the actual upstream stack, not just
  PiPhi's Python wrapper. Current docs end 32-bit support in April 2027.
- **rtl_433:** upstream documents portable Linux/macOS/Windows builds.
  Prefer direct native SDR ownership; drivers, decoder/libs and exclusive
  leases still require work. Its Windows native target remains undeclared.
- **go2rtc:** upstream publishes native desktop binaries; FFmpeg is separately
  required for transcoding. Prefer native desktops with explicit binary/codec
  packaging, licensing, authenticated bindings and UDP/ICE qualification.
- **Atmotube:** its pinned TinyGo Bluetooth **0.14.0 already has WinRT and
  CoreBluetooth backends**. Missing PiPhi desktop implementation is not a missing
  upstream Windows BLE backend. macOS needs local/Xcode builds and UUID identity.
- **BLE gateway:** versioned Bleak **2.0.0** docs list Windows 10 build 16299+,
  BlueZ 5.55+ and macOS 10.15+. Do not substitute current Bleak 3.x Windows minima.
  PiPhi still needs scan-mode/identity/consent work; macOS cannot passive-scan
  through CoreBluetooth.
- **Matter controller:** favor host-network Linux containers and investigate
  native macOS. Upstream OS requirements exclude Windows/WSL, conflict with
  README Windows BLE hints, and contain stale Python wording. No PiPhi Windows
  controller compatibility follows. The Windows Docker architecture target
  requires a separately qualified bridged Linux VM/host on the device LAN,
  **not ordinary Docker Desktop host mode**. That management/binding path remains
  implementation work; the existing Docker candidate is not promoted.
- **I2C/SPI:** exact Linux nodes or specifically selected desktop USB bridges.
  Adafruit documents MCP2221 I2C across all three OSes; PyFtdi explicitly calls
  Windows untested/not officially supported. No automatic driver replacement,
  exposed internal Mac bus, or physical execution is implied.

Docker Desktop **4.34+ has opt-in host networking**, but only at layer 4;
it does not make a Linux guest equivalent to host link-local interfaces.
Docker's USB/IP procedure needs a privileged helper/host namespace access and
does not guarantee device compatibility. These are trade-offs, not instructions
or permission to run privileged helpers.

## Evidence and reproducibility

- [`backend-research-assessments.json`](backend-research-assessments.json):
  reviewed package findings, source IDs, target revisions and remaining risks.
- [`backend-research.json`](backend-research.json):
  URLs, UTC retrieval times, final URLs, content hashes, failures, all 58
  per-package/per-OS rationales, alternatives, dependency declarations and plans.
- [`backend-preferences.json`](backend-preferences.json): manifest-generation
  policy; each manifest rationale includes direct citations and a ledger key.
- [`deployment-review.md`](deployment-review.md): complete OS matrix, plans and
  undeclared-target versus operational-preference gaps.
- [`backend-preferences-provisional.json`](backend-preferences-provisional.json):
  exact hash-guarded predecessor, retained to avoid overwriting unfamiliar work.

The collector fetched **69 of 71** sources. Awair returned 403 and MET failed
local certificate validation; neither failure is evidence. Awair's discovered
official page and MET's separately readable terms inform the limitations, not
new endpoint/OS guarantees. The SolarEdge landing page is a JavaScript shell,
not independently verified OAuth endpoint evidence. Moving documentation is
not proof that every pinned library version has identical behavior.

Snapshots remain outside the repository. The ledger retains their hashes and
reviewed findings; reretrieving moving pages may change content. No downloaded
content was executed. Collection never disables certificate verification.

```bash
python scripts/collect_backend_research.py --output /absolute/fresh/external-directory
python scripts/build_backend_research.py --snapshots /absolute/fresh/external-directory
python scripts/review_deployments.py --refresh-preferences
python scripts/review_deployments.py --report
python -m unittest discover -s tests -p 'test_*.py'
python scripts/validate_monorepo.py
```

Use a fresh external directory appropriate for the host. Initializing the
predecessor is a one-time operation restricted to its exact reviewed digest;
normal regeneration must not use `--initialize`. A failed retrieval needed by
an assessment stops generation, rather than silently dropping a citation.

No apps, devices, installers, signing changes, releases, publications or runtime
migrations were performed. Both Mac architectures, Windows/ARM variants and
actual hardware remain separately qualified implementation targets.
