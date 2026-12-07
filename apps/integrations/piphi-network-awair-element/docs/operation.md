# Awair operation and recovery

Select the backend explicitly. Docker runs the normal Core-connected integration;
the Windows native pilot is loopback-only and pull-only. Neither backend should
silently fall back to the other after a failure.

## Docker

From this app directory, build a local image with `docker build -t piphi-awair-local .`.
This is a local source build, not a published or admitted release. Supply the
runtime's instance identity, private token and Core address through the deployment's
protected environment mechanism (`PIPHI_CONTAINER_ID`,
`PIPHI_INTEGRATION_INTERNAL_TOKEN`, `PIPHI_CORE_BASE_URL`).
Do not put credentials in image layers, source control, command-line arguments or
shared diagnostics. Never enable `PIPHI_ALLOW_UNAUTHENTICATED` in production.

Use a separate writable volume at `/var/lib/piphi` for each instance. The image
runs as UID/GID 10001; an operator-supplied bind mount must be writable by that
identity. Do not solve permissions by running the image as root. Preserve this
volume when replacing a stopped container: it contains configuration snapshots
and the automation action ledger.

Start through the selected Docker/Core deployment, publishing port 3665 only
where the authenticated Core runtime channel requires it. Core must be reachable
from inside the container; its loopback address is not the host's loopback.
The normal backend starts mDNS browsing. Do not start it on a household network
for an unapproved test. Host/multicast routing and Local API enablement remain
operator prerequisites, not firewall changes made by this app.

`GET /health` (also used by Docker's healthcheck) is process/contract health, not
proof of device availability. Authenticated `/diagnostics` reports aggregate
availability; `/state` reports stale/unavailable readings after connection failure.
Never treat retained last-good values as fresh. Diagnostics deliberately omit
device addresses, names and credentials.

Use a graceful Docker stop (`docker stop --time 30 <instance>`), not a forced kill.
Shutdown cancels app device polling and closes device HTTP clients as well as
discovery resources. On the next normal start, configuration restoration uses the
SDK's snapshot/Core synchronization. Previously accepted offline devices remain
unavailable and retry with bounded backoff; restoration is not new device proof.
Preserve device identity when investigating a replacement at the same address.
Do not clear saved state or automatically switch backends to bypass a failure.

## Windows native pilot

Use only the explicitly selected Core/Chief native-pilot flow and an exactly
pinned, independently admitted artifact. Install stages a stopped activation;
Start is a separate operator action. Do not run the Docker command as a native
installer or bypass signature verification to execute a source-built EXE.

The native entrypoint requires a private per-launch inbound token and refuses
unauthenticated execution. It binds `127.0.0.1` on the assigned `PORT` (default
3665). The Chief credential is never outbound Core authority. No mDNS browsing,
startup Core fetch or outbound telemetry is enabled in this mode.

After each start, explicitly apply the saved direct-IP configuration through
Core. Native device configuration is memory-only: a running process or successful
health response does not mean it is configured, ready, or collecting readings.
Stop/start invalidates the previous apply acknowledgement. Stop and uninstall
through the same native-pilot identity, not generic Docker controls.

If a lifecycle/configuration operation is pending or uncertain, inspect its
original operation/provider identity and diagnostics. Do not retry with a new
operation ID, remove/reinstall, or edit metadata to unlock it. Only use Core's
evidence-bound stop reconciliation when offered. Updates/rollback and automatic
configuration reapplication are not supported by this pilot.

## Evidence boundary and remaining blockers

Source tests use socket-free device fixtures. They do not prove physical
disconnect/reconnect, Docker networking, clean-machine installation, Windows
service/reboot behavior or unattended collection.

The 0.1.17 native development artifact has limited real Core/Chief and one-device
firmware 1.4.1 evidence, but is signed with a development-only certificate.
Production publisher trust, actual frozen-dependency inventory/SBOM, supported
host installer/service ownership, update/rollback and wider physical
reconnect/network qualification remain separate release blockers. Never ask
ordinary users to trust the development certificate. See
[the native pilot](windows-native-pilot.md) for historical build details; its
early unpublished/token-forwarding notes describe earlier pilot stages, not the
current Core/Chief evidence.
