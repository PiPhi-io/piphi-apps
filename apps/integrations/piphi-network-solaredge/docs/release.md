# Release gates

SolarEdge uses the monorepo's managed, namespaced release:
`apps/piphi-network-solaredge/v0.3.1` publishes
`ghcr.io/piphi-io/piphi-network-solaredge:0.3.1` for `linux/amd64` and
`linux/arm64`.

Gates are intentionally separate:

1. Source PR: package tests, experience check, schema validation, container
   build, secret scan, review, and merge.
2. Immutable source tag: it must name the merged source commit and must not
   already exist.
3. Managed release: the workflow checks out the exact tag, builds both
   architectures, emits checksums, SBOM and provenance, publishes OCI
   attestations, and creates the GitHub release.
4. Exact-digest qualification: run `scripts/verify_published_image.py` and
   `scripts/qualify_release_image.py` against `name@sha256:digest`, never a
   mutable tag. Verify labels, healthcheck, non-root user, volume, read-only
   operation, route fail-closed behavior, both architectures, and attestations.
5. Registry PR: update version/ref/image/exact digest and V2 metadata while
   preserving `stable`, rollout `100`, lifecycle `active`, `bronze`, and
   qualification `unverified`. Run the whole registry validator/governance
   suite, review, and merge.
6. Post-merge: wait for source and registry default-branch CI, then record the
   source commit, tag, release URL, image digest, architecture digests,
   attestations, registry commit, and CI runs in `release-evidence.json`.

No credentials or live SolarEdge account are part of these gates. The release
qualifier uses no provider network calls. Live consent and site behavior remain
an explicitly separate qualification activity.
