# Release contract

Release `v0.2.0` is produced only from the immutable tag by the default-branch
workflow. It runs locked tests, lint, validation and package builds; publishes
`linux/amd64` and `linux/arm64`; emits checksums; enables BuildKit SBOM and
maximum provenance; adds a GitHub OCI attestation; and qualifies the exact
`image@sha256:digest` before creating the GitHub release.

The qualifier checks platforms, OCI labels, SBOM/provenance attestations,
non-root image user, healthcheck, read-only execution, healthy `/health`, denied
unauthenticated runtime routes, and accepted authenticated routes.

These checks are executable evidence. Governance remains draft, 0% rollout,
active, unrated, and qualification unverified.
