# Per-package native and Docker choices

The [catalog-wide review](deployment-catalog-review.md) now extends the initial
pair below to all 58 integration/service manifests while preserving existing
proxy paths and implementation blocks.

Windows is a host platform, not a requirement to ship every integration as an
EXE. A Linux container on Windows Docker Desktop and a native worker are
different deployment backends. Parents and platform services choose independently.

## Shared manifest contract

The optional `deployment_options` field uses
[`contracts/deployment-options.v1.schema.json`](../contracts/deployment-options.v1.schema.json).
This copy matches Core commit `6b1c9500`:
`contracts/integrations/deployment-options.v1.schema.json`.
UTF-8/LF SHA-256:
`9c630395c01c24251407bc153245e07e605372dd8fc47813ec85413adeb30e88`.
App-tooling validation checks field types, backend names, preference membership,
unique bounded requirements and unknown fields without adding CI dependencies.

```json
{
  "deployment_options": {
    "schema_version": 1,
    "platforms": {
      "linux": {
        "preferred_backend": "docker",
        "backends": {"docker": {"status": "supported"}}
      },
      "windows": {
        "preferred_backend": "docker",
        "backends": {
          "docker": {
            "status": "candidate",
            "requirements": ["selected-sdr-access", "host-container-routing"]
          }
        }
      }
    }
  }
}
```

Keys name the **Core host OS**. Requirements are identifiers, not commands,
acknowledgements or permissions to install software. Core must verify relevant
capabilities separately. The preference must reference a declared backend.

- `candidate`: planned path, **not eligible to execute**.
- `supported`: package declaration, not automatic artifact admission, physical
  certification or proof the current Core host supports that backend.
- Existing `platforms`, executable `runtime` definitions, artifact targets and
  release assets are not expanded by adding candidate declarations.
- Do not mark a candidate supported merely because source builds or a Linux
  image exists. Qualify lifecycle/auth/network/state and hardware claims first.
- A parent's preference does not propagate into its companion service.
  Required/optional dependencies remain explicit in `requires.services`.

Core's first consumer provides authenticated `/integrations/runtime/options`
and optional `backend` on `/integrations/run/image`. It rejects invalid,
candidate, unavailable and unverified-requirement choices without fallback.
Packages without the field retain old behavior. Older consumers may ignore it:
**do not** broaden executable Windows metadata before implementation/qualification.

## First declarations: rtl_433

`piphi.service.rtl433-bridge` retains Docker as its **operational** preference.
The [upstream research](backend-research.md) now recommends native SDR ownership
as an architectural target, but no native execution backend is declared.
Its existing Windows Docker candidate requires a
Linux Docker engine, selected SDR access, exclusive receiver ownership,
reconnect behavior, authenticated ingress and correct host/container routing.
The bridge does not need a Windows EXE merely because Core runs on Windows.

`piphi-network-433mhz` now prefers the native Windows candidate, independently
of the bridge's operational declaration. This corrects the initial Docker-default
preference; it does not implement a native bridge or an admitted signed parent
artifact. Both candidates still need a qualified bridge and
authenticated/routable packet delivery. No status or requirement was changed.

Linux support and existing OCI image/version remain unchanged for both.
No Windows executable runtime block, supported platform entry, release asset
or automatic provisioning path is added.

Docker Desktop/WSL2 does not automatically expose a Windows USB SDR. Qualify
receiver attachment/forwarding, driver ownership, disconnect/reconnect and
restart persistence, or separately approve a remote Linux receiver.
Container `127.0.0.1` is not the host or another container; existing Linux ingress
defaults must not be copied into an unqualified mixed topology. Packet fixtures
can test software without claiming physical RF compatibility.

## Remaining work

Core's first selector leaves Windows Docker unavailable: complete backend-aware
lifecycle/log/update behavior, non-mutating preflight, requirement verification
and authenticated mixed bindings are still needed. No Docker installation,
device attachment, driver changes, radio scan, trust change or publication occurs.

The first declarations covered this pair. The subsequent catalog-wide review
adds candidate options where safe, not a blanket Windows enablement. Continue
reviewing each dependency/transport before promotion; do not replace physical
claims with software fixtures.

## Checkpoint validation

- 15 repository tooling tests passed (`python -m unittest discover -s tests -v`).
- All 68 packages in 66 app directories passed metadata validation.
- Both rtl_433 package release-contract scripts passed.
- Ruff passed for the new validator and tests.
- Core's real parser and the shared JSON Schema accepted both app declarations;
  Linux resolved to Docker and neither Windows candidate became eligible.

These are source/contract checks, not container execution or physical receiver
qualification. No new image, EXE or release was built/published by this change.
