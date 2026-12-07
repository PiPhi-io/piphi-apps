# Six-app Windows development builds

Built from Apps source `8c5766cc1a18503446ebcbedeb27918c75199fd7` using
CLI `26083dfdee48ebb941e92d3908a9c2b290108ec9`, Python 3.12 and
PyInstaller 6.20.0. Each app used a private source installation and build
environment; `pip check` passed. These are **unsigned development artifacts**,
not signed release assets, release-locked dependencies, complete SBOMs, or
Core/Chief artifact admission evidence. Existing versions/tags are unchanged.

## Local artifacts

Paths below are relative to the retained local directory
`%LOCALAPPDATA%/Temp/opencode/six-app-windows-builds/`.
They are not public download links. The parent independently checked all six
artifact hashes.

- Awair: `awair/output/awair-element-local-api-windows-amd64-unsigned.exe`
  - SHA-256: `607151971333b3dfd6b3d881275cb339a9bea2033bc4d5a0f27b8bb4c2d46ee5`
  - Evidence: `awair/report.json`.
- Waste Collection: `waste/output/waste-collection-windows-amd64-unsigned.exe`
  - SHA-256: `22e11aac5a82b6dd1cd0ff7f53df82b052e40093d0ebdc98b396cbaaafa611a1`
  - Evidence: `waste/report.json`.
- WLED: `wled/artifact/piphi-network-wled-windows-amd64-unsigned.exe`
  - SHA-256: `36ec2d94c730a5ecac5621716c68f1181e470eab0c81567a4c0ffb5412de159c`
  - Evidence: `wled/result.json`.
- Shelly: `shelly/artifact/piphi-network-shelly-windows-amd64-unsigned.exe`
  - SHA-256: `f91c0ef7e91e570585cd8f395d9fa1bc65dcc53ba49e5c92b38ea1d405aa33fd`
  - Evidence: `shelly/result.json`.
- MET Norway: `metno/artifact/piphi-network-met-no-windows-amd64-unsigned.exe`
  - SHA-256: `f4b783631c3cc31f4ee9a5448cc0321ec3a8b52ce6ae36620f154e1cc343ecc0`
  - Evidence: `metno/result.json`.
- TP-Link/Kasa: `tplink/artifact/tp-link-kasa-local-api-windows-amd64-unsigned.exe`
  - SHA-256: `3542288efcfaa7b980d19dc8e48d9d2cb73131bf6a6e1e448e244cefdc53feb9`
  - Evidence: `tplink/result.json`.

## Brief executable smoke

Awair, Waste Collection, WLED, Shelly and TP-Link launched their exact frozen
executables, returned loopback health HTTP 200 with no configured devices,
logged graceful application shutdown, and closed their owned processes/ports.
CTRL_BREAK returned launcher exit 3, not zero; this is recorded rather than
represented as a clean-zero process-exit check.

Awair, Waste and TP-Link also returned 401 without a token and 200 for their
tested authenticated diagnostics/empty-state request. WLED rejected its
unauthenticated request with 401. Shelly returned 503 for deliberately incomplete
runtime authentication; its fully configured token-mismatch path was not
exercised by this smoke.

**MET Norway did not launch:** Windows App Control blocked process creation
with `WinError 4551`. Its build succeeded, but health/authentication/shutdown
are unverified for these frozen bytes. No policy bypass was attempted.

No live Core, account login, forecast API request, physical-device discovery
or control, host trust change, service replacement or signing occurred.
Awair/Waste retain restricted native entrypoints; the other four profiles
remain `unqualified-development` ASGI launchers.

## Source and remaining review

The six app fixes have focused source regressions. After the build snapshot,
MET's Linux CI selects `coverage-posix.ini`, excluding only the Windows-only
ACL module from the POSIX denominator; the threshold remains 85%.
The reported Linux run passed 63 tests (10 skipped), 87.17% coverage.
The unchanged Windows command passed 71 tests (2 skipped), 88.70% overall,
including 96% for the Windows ACL module.

The subsequent source-review metadata refresh is not included in these local
binaries: it records immutable reviewed inputs without changing deployment
options, platform support status or native admission. Any CI-built artifacts
from the final PR head are separate bytes and must retain their own receipts.
Do not relabel these local artifacts as built from that later head.
