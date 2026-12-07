# Managed Windows release preparation

Docker remains the intended default. The optional native release target is
Windows x64; macOS is not qualified. Source version `0.5.0` does not mean a
published image or signed native artifact exists. Preserve the released `0.4.2`
assets.

## Publisher-bound payload

Managed admission requires a PiPhi-owned Authenticode-signed launcher, not a
signature on upstream Node. All executable code, dependencies, notices and
`piphi-runtime.json` are bound to a payload inventory hash embedded as a managed
resource in the launcher's signed `.text` section. The archive digest and normal
Chief trust policy are independently mandatory.

Use an immutable committed source revision and reviewed Node 24, Mosquitto,
OpenSSL and VC runtime inputs with actual upstream notices. PiPhi redistribution
terms are an informative warning during operator staging, not a substitute for
upstream notices and not an invented redistribution grant.

Preparation order:

1. Build the worker and an initial launcher with
   `scripts/build_mqtt_windows_launcher.py --output <new launcher.exe>`.
   Stage the reviewed payload with `scripts/stage_mqtt_native.py`; include the
   launcher in the native input inventory.
2. Generate only the publisher review/signing input:
   `scripts/package_mqtt_native.py --staging <absolute staging> --managed --prepare-binding --output <new payload-integrity.json>`.
   This operation emits no archive and does not claim admission.
3. Review the inventory. Build a new bound launcher with
   `scripts/build_mqtt_windows_launcher.py --output <new bound launcher.exe> --payload-integrity <payload-integrity.json>`.
4. Sign the bound launcher with the approved production Authenticode identity
   using the publisher's signing process. Do not change machine trust roots,
   invent verification evidence, or treat an unsigned launcher as admitted.
5. Restage with the signed launcher and its updated input hash, keeping every
   other payload byte, source revision and package version unchanged.
6. Assemble the final archive with
   `scripts/package_mqtt_native.py --staging <absolute new staging> --managed --output <new archive.zip>`.
   Assembly rejects missing/mismatched bindings, including an unsigned-overlay
   marker. It is structural verification, not Authenticode verification.
7. Produce local release metadata with
   `scripts/mqtt_release_metadata.py --archive <archive.zip> --base-url <public release directory> --output-directory <new directory>`.
   Without `--publisher`, this writes only the file-level SPDX SBOM and unsigned,
   archive-bound provenance statement. It never emits a supposedly verified
   artifact set for an unsigned build.
8. After signing, pass `--publisher <actual Authenticode SimpleName>` to that
   metadata command. A successful Windows Authenticode verification for that
   exact publisher is required before `native-artifact-set.json` is emitted.
   Review the real SBOM/provenance and attach these files through the normal
   registry/release process. Chief performs
   actual signature/trust admission. Do not populate registry metadata with
   placeholder URLs, signer identities or claims of verified signing.

## Core backend selection and updates

The normal authenticated registry install request accepts `backend: "native"`
for MQTT. Omitting it keeps Docker as the default, including on Windows.
Planning/options check a live Linux engine or a compatible local Windows x64
Chief plus published native artifact metadata. Availability permits an install
attempt; it never substitutes for Chief's actual signature/trust admission.
There is no fallback to a different backend.

Native installation stages through the authenticated managed Chief session,
not Docker, PM2 or the development HTTP adapter. The normal start/stop/status
paths use the persisted backend. Principal synchronization and listener updates
retain encrypted private snapshots and revision correlation.

Before a native binary update, stop the broker through Core. Update the
integration using an admitted published artifact of the new package version,
then start it again. Runtime identity and private broker state are retained.
A known candidate-configuration rejection restores the old admitted activation,
stopped; an unknown reply remains reserved for an exact retry. Do not switch
the backend as part of a package update.

Docker replacement waits for fresh successful authenticated container health
before committing the new handle and removing the previous one. Failed
readiness cleans up the candidate before restarting the previous broker.
Exposed listeners still require real TLS material; the tooling does not
invent certificates or alter machine trust to make configuration pass.

The launcher is excluded from its own payload inventory to avoid a hash cycle.
The inventory itself is bound by the signed launcher. `bundle-manifest.json`
is excluded because its input lock includes the final signed launcher hash;
it cannot authorize changes to the independently bound executable payload.

## Focused operational checks

- Windows: run Chief's `qualification/qualify_mqtt_managed.py` against a private
  source bundle for TLS/authentication, principal ACLs, rotation, retained
  persistence, periodic health and owned crash recovery. Its fixture installer
  and in-process transport do **not** qualify production signing or live
  Core HTTP/WebSocket/UI integration.
- Docker: run the affected broker smoke on an approved Linux-container engine.
  Docker Desktop additionally needs real private-file mounts and host/container
  routing checks; source/unit tests do not establish those properties.
- Fresh health must precede consumer bindings. Native probes are generation-
  and revision-bound (45-second maximum age); Docker requires a running broker,
  healthy container status and a successful probe completed within 75 seconds.
- Stop and uninstall preserve broker data. Keep the private snapshots,
  ownership journals and tokens together. Never delete stale locks to force
  startup or reclaim a runtime using only a PID.

Neither these scripts nor the focused source smoke install global services,
modify firewall/trust configuration, publish releases, or advance Core alpha.
