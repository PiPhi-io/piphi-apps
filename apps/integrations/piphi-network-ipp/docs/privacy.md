# Privacy and security

The integration communicates only with explicitly local IPP/IPPS targets. It rejects public, multicast, unspecified, loopback, and link-local resolutions to limit SSRF and DNS-rebinding exposure. Loopback can be enabled only in non-production test processes.

IPPS always verifies the certificate and never falls back to IPP. A custom CA must be mounted under `/run/secrets`. Optional printer credentials are sent only with the configured request, stored in a private mode-0600 runtime file for restart restoration, and recursively redacted from state, telemetry, events, diagnostics, and errors.

Only `GET /health` is public. The Core container ID and runtime token are both required in every mode. Missing provisioning prevents restoration and polling. Saved printer credentials are restored only for their owning container.
