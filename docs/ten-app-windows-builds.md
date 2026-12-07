# Ten-app Windows development builds

Ten isolated app tracks produced focused source fixes and unsigned Windows
amd64 executables using CLI `26083dfdee48ebb941e92d3908a9c2b290108ec9`,
Python 3.12 and PyInstaller 6.20.0. Build dependency checks passed. These
are development artifacts, not signed releases, installer/service
qualification, release-locked dependencies, complete SBOMs or Core/Chief
admission evidence. Versions, deployment choices and backend statuses remain
unchanged.

## Exact local artifacts

Paths are relative to the retained local directory
`%LOCALAPPDATA%/Temp/opencode/next10-windows-builds/`, not public downloads.
Each artifact belongs to its app's exact source commit below, not to the
later combined branch or a future CI build. The parent independently checked
all ten SHA-256 values.

- **Airthings**, source `1e285249983e2fcd8a6a65cb54c7ade6b10237d5`
  - EXE: `airthings/output/airthings-consumer-cloud-api-windows-amd64-unsigned.exe`
  - SHA-256: `d67c4fb6491a8fa13146f47fa085a39c4ae4108a1a9d14958144b16fa27bbadf`
  - Evidence: `airthings/handoff.json`.
- **Aqara**, source `32ac5c7a512d75162c2d1e877841f002ff0739e0`
  - EXE: `aqara/windows-private-followup/output/aqara-open-api-windows-amd64-unsigned.exe`
  - SHA-256: `da3a8aca9e7415b220b9973b3984a1672bebf01ab2aa0e9994b113f0ef409356`
  - Evidence: `aqara/windows-private-followup/result-evidence.json`.
- **Daikin Onecta**, source `41c4ce31f333625308d3158196d941d7f12cd3b0`
  - EXE: `daikin/native-41c4ce3/piphi-network-daikin-onecta-windows-amd64-unsigned.exe`
  - SHA-256: `320c43a385143b6d43e3e777b826a5ea2f507a496cf27a7d36bc02fa1f8dd73a`
  - Evidence: `daikin/report.json`.
- **Huawei Solar**, source `4cdc5465569436fd6388228f5ddcf198093f10c4`
  - EXE: `huawei-solar/output/piphi-network-huawei-solar-windows-amd64-unsigned.exe`
  - SHA-256: `97425ca31a73246147e390e8dd6f8ea139742f2c8e677d440c35cb60235cfe80`
  - Evidence: `huawei-solar/evidence.json`.
- **Kaiterra**, source `75f5a1162e2ee67365833eb2aa62f14bf2a9e0ff`
  - EXE: `kaiterra/output/piphi-network-kaiterra-api-windows-amd64-unsigned.exe`
  - SHA-256: `a9c74d232cdb954d327da72d1ecb4c903a8d590c04e0af265bc251071b192d5a`
  - Evidence: `kaiterra/verification.json` and `kaiterra/smoke.json`.
- **Midea AC**, source `2885cd4164021e1ef8032f3a5efe684265ccfaa9`
  - EXE: `midea/output/piphi-network-midea-ac-lan-windows-amd64-unsigned.exe`
  - SHA-256: `6353feac0117bcdc1f3172c3ec01c354ed1e2b5468e0b27d35c05a713c7dade7`
  - Evidence: `midea/verification.json` and `midea/smoke.json`.
- **MikroTik**, source `adee9dea75ed04150a3966cedab6c1d95e0481fa`
  - EXE: `mikrotik/output/piphi-network-mikrotik-router-windows-amd64-unsigned.exe`
  - SHA-256: `b6985efb915d012741222441fce739eb99bd2c26e0104b809022ffb923d95821`
  - Evidence: `mikrotik/result.json`.
- **NUT**, source `4c8046aebfd7a0360b6f6b952c6386ced8c2b8d8`
  - EXE: `nut/privacy-4c8046a/output/piphi-network-nut-windows-amd64-unsigned.exe`
  - SHA-256: `62112aa0a59294699edb85f98a354744d5d65ca231a349b22436033538c995dc`
  - Evidence: `nut/privacy-4c8046a/task-evidence.json`.
- **Octopus Energy**, source `3cf85b5cc578b106700d0547b995010e4443dcea`
  - EXE: `octopus/native-followup-3cf85b5/output/piphi-network-octopus-energy-windows-amd64-unsigned.exe`
  - SHA-256: `dbb6a772bef17a99f093c421ebc03efc497eab6171cdcccbefc7052dd5bbf431`
  - Evidence: `octopus/native-followup-3cf85b5/verification-result.json`.
- **OpenEPaperLink**, source `205b41c42412275ec928fd817caeff1d5f98d55b`
  - EXE: `openepaperlink/privacy-followup/output-205b41c/piphi-network-openepaperlink-windows-amd64-unsigned.exe`
  - SHA-256: `4905f86b7a91d10f4fb5f2b61195154025815d58d09f465dc9419a133846fe25`
  - Evidence: `openepaperlink/privacy-followup/evidence.json`.

Earlier artifacts and receipts remain separate. In particular, Aqara's older
successful smoke cannot establish startup for its rebuilt private-storage EXE.

## Source checks and review

The parent reran the final app suites: Airthings 81, Aqara 170, Daikin 34,
Huawei 38, Kaiterra 36, Midea 55, MikroTik 43, NUT 88, Octopus 53 and
OpenEPaperLink 40 passed. NUT retains its 90% coverage gate (93.31% measured);
OpenEPaperLink retains 80% (83.03% measured). Windows ACL adapters are counted
on Windows. Their POSIX coverage configurations omit only the Windows-only
module, not application behavior. Existing unrelated lint/format debt was
not relabeled as passing.

Independent source review found no blocking findings in the nine-app combined
snapshot `0426244963ae145dcce9e7aa462a65032b851ee9` and the additional
OpenEPaperLink changes through `8c33aac`. This does not establish live-device,
account, Docker or frozen configured-state qualification.

## Brief executable smoke and limits

Nine final local executables launched with empty state on loopback, returned
health 200, rejected an unauthenticated protected request with 401, and logged
graceful shutdown with owned processes exited and ports closed. CTRL_BREAK
returned launcher exit **3**, not clean-zero.

**Aqara's final EXE did not launch:** Windows Application Control rejected
process creation with `WinError 4551`. No bypass was attempted. Health,
authentication and shutdown are unverified for those rebuilt bytes.

Nonempty private-state restart and unsafe-ACL rejection were tested in source
fixtures for Aqara, NUT, Octopus and OpenEPaperLink. OpenEPaperLink's final EXE
also persisted empty state with independently verified private file/directory
ACLs. The other empty-state EXE smokes do not exercise configured private
storage or provider/device paths. Unknown existing Windows ACLs require the
documented explicit operator migration, never automatic takeover or repair.

No real account login, provider request, equipment discovery/control, live Core
operation, service replacement, firewall/trust or App Control change, signing
or release occurred. Real provider/hardware, Linux/Docker execution,
installer/service ownership and normal native admission remain separate work.
Midea vendor cleanup uses a private SDK method tested against locally resolved
msmart-ng 2026.11.1. MikroTik's existing private-CA path restriction and
synthetic example telemetry remain limitations. Daikin's build warned about
absent optional timezone data; Octopus's required London timezone data is now
declared and confirmed in its exact EXE.

The subsequent source-review metadata/report refresh does not change these
local artifact receipts. CI artifacts from any later head are separate bytes
and must retain their own provenance and smoke results.
