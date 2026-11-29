# Release

This package uses the monorepo's namespaced immutable release workflow.

Before cutting a release:

- Set `manifest.json.version` to the release version.
- Set `runtime.linux.container.image` to the final registry image.
- Set `maintainer.name` and `maintainer.website` to the publishing owner.
- Run every command in `piphi-app.json` and build the container.
- Run `scripts/qualify_release_image.py` against the candidate image with exact
  version, revision, manifest, and behavior digests.

The workflow is triggered manually from the protected default branch only after
the source change is merged. It builds the already committed semantic version
for `linux/amd64` and `linux/arm64`, publishes a namespaced immutable release,
and records the exact OCI digest. It verifies labels, SBOM, provenance,
attestations, non-root/read-only execution, health, and denied unauthenticated
routes before a separate registry proposal may be merged.

Images starting with `ghcr.io/` publish to GitHub Container Registry. Images
using `docker.io/org/image:tag` or `org/image:tag` publish to Docker Hub with
the `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` repository secrets.

Current image target:

```text
ghcr.io/piphi-io/piphi-network-bermuda-presence:0.2.2
```

The marketplace entry must remain `draft`, rollout `0`, lifecycle `active`,
quality `bronze`, and qualification `unverified`. Physical gateway, radio, and
measured room-transition qualification remain unverified and are not release
claims.
