# MET Docker selected-port preparation

Date: 2026-12-08. Draft source fix only; not a release or managed-onboarding claim.

## Reproduction and change

The old local Linux image `9b857d282ad9d9335411b1e7bde6423a568fc063395c5fbed3f705fbc1935fe2`
served health on 8090 with `PORT=18091`; 18091 was unreachable. A disposable,
network-disabled normal-CMD regression failed before correction. The unit test
executing the image health command also failed on the selected-port assertion.

Implementation `e2c728cd121a41ae4583473025e27bb6d0ac3a9e` uses the existing module
entrypoint and `runtime_port()` for both startup and health. Default stays 8090.
The entrypoint disables access logs, retaining the previous container behavior;
direct module/native launches now also suppress access logs.

The existing image qualifier now restarts on `PORT=18091` with networking
disabled for restart and soak as well as fixture stages. No provider request
is required or permitted by these container network settings.

Only MET's immutable source-review pin was advanced; the existing deployment
report was regenerated. No package version, dependency, lock, authentication,
provider/TLS policy, configuration identity, state path, deployment eligibility
or native admission gate changed.

## Verification

- Package-only Windows suite: **75 passed, 2 skipped, 89.78% coverage**,
  unchanged 85% gate. Existing skips cover POSIX mode-bit enforcement and
  unavailable host symlink privilege.
- Repository root tests: **90 passed**, after the expected stale-pin failure
  was resolved through MET's immutable source review.
- Existing deployment/preservation check: **58 packages passed**.
- Scaffold validation, changed-file Ruff and whitespace checks passed.
  Full-package Ruff reports **21 diagnostics, all in unchanged files**;
  no clean whole-package lint claim.
- Final local Linux/amd64 image/index:
  `sha256:e3951e7cf5d5ef00fa831e6c5497cbc72563e47556ba2bd41de6706b60e2af70`.
  Build source label: `e7a313deec99d333697749a39cb44d18f7776b0c`.
- That exact image passed the repository qualifier: deterministic
  fresh/stale/recovery, persisted restart on non-default port, actual image
  health checks, authenticated restored-last-good state, unauthenticated denial,
  non-root user, read-only root, writable private state volume, and 65-second
  health soak. All three qualifier containers had networking disabled.
- No qualifier containers or state volumes remained afterward.

The final documentation/import-format-only follow-up does not change image
inputs; image evidence remains attributed to the exact source label above.

## Remaining boundaries

Self-review only. Independent technical review, CI on the eventual PR head,
Core-managed onboarding, update/rollback, live-provider acceptance,
multiarchitecture artifacts, release/provenance and registry promotion remain
separate. This local development image carries version 0.1.2 but does not
replace or republish released 0.1.2. Reolink's pending review work is excluded.

## Core import follow-up

CI at original draft head `ae3ee54` completed with 48 successful checks and one
intentional Windows-Python skip. Independent technical review found no blocking
port-fix issue and independently reran 75 package tests (coverage disabled),
90 root tests and 58-package preservation. That evidence does not qualify the
later import correction below.

A real Core HTTP baseline using a fresh PostgreSQL database/owner and no
forecast configuration reached planning but returned HTTP 422. Its outer
120-second orchestration timed out before returning its report. Recovered
private diagnostics identify four errors: empty manifest entities, unsupported
`state` kinds for both forecast arrays, and offline support normalized to
`unspecified` from the noncanonical `stale_last_good` value. No MET runtime was
started. Only that run's labelled Core/PostgreSQL containers and volumes were
removed; no fixture leftovers remained. This is a failed run, not acceptance.

The same errors were reproduced through Core's real
`normalize_integration_manifest()` and `validate_manifest_contract()` before
changing the producer. Three new package regressions failed first.

The producer correction declares the existing `met-no-location` entity
template, uses `sensor` for the two read-only array capabilities in both
manifest and runtime contract, and declares canonical `partial` offline
support. Duplicate `connected` capability metadata is removed from the runtime
template without changing its capability set. No array payload, configuration
or device ID, private state, authentication, provider behavior, dependency,
deployment option or admission gate is changed. Core validation is not relaxed.

After correction, real Core normalization/validation passes and package-only
tests pass **78 tests, 2 existing skips, 89.78% coverage**, unchanged 85% gate;
scaffold validation passes. Changed runtime metadata requires refreshed image
evidence: the earlier `e3951e7...` image is port-fix evidence only. New-head
independent re-review, root/preservation checks, image and real managed
acceptance are tracked separately, not inferred from the earlier head.
