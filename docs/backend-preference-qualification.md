# Researched backend recommendations: local verification

## Current research revision — 2026-12-02

All 58 manifests now have cited OS recommendations and three implementation
plans. See [research methodology and limits](backend-research.md) and
[`backend-research.json`](backend-research.json) for all findings and receipts.
69 of 71 public documentation snapshots were retrieved; failures and
JavaScript-only landing pages are not treated as compatibility evidence.

Current local results:

- **48 repository tooling tests pass**, including the PR-preparation regression
  for Git's Windows CRLF checkout of the hash-guarded predecessor.
- **68 package records** pass monorepo metadata validation.
- Independent JSON Schema validation accepts all **58 reviews**.
- The existing Core selector parses all **45 execution-option objects**.
  Compared directly with immutable merged Apps `5123f34…`, all Linux/macOS
  selector projections and every OS's eligibility/reason codes are unchanged.
  Exactly **34 Windows candidate preferences** change Docker → native.
- Direct base-commit comparison proves unchanged runtime/platform/version,
  dependency, capability, artifact, backend-status and requirement fields.
- Native targets without execution declarations retain their current operational
  preference: five declared Linux Docker-only paths and Windows rtl_433.
  BLE's legacy path is also not migrated. No backend was added.
- **330 pinned packaging/entrypoint hashes** remain verified.
- Scoped Ruff and `git diff --check` pass (Git reports existing Windows
  line-ending conversion warnings, not whitespace errors).
- Current independent receipt:
  `C:/Users/KelFor3xWin/AppData/Local/Temp/opencode/verify-researched-backends-20261202.json`.
  Core selector SHA-256 remains
  `2c292513c68cc7647cc5f1b51b03ef214071c7e656101635a74efc6aaadb036c`.

These are local checks, not new CI or runtime qualification. No app, device,
installer, release, signing/trust change or publication was performed.
These checks were recorded locally before PR publication, not as remote CI.
Core's alpha-publication hold is unchanged.

## Earlier provisional cleanup (historical)

Preference-only cleanup approved by the user before further macOS work.
Base: Apps `5123f3466c88d467157effd49c7efc6f2f0c4894`.
All 47 integrations and 11 services have explicit advisory per-OS choices,
including architectural targets for unfinished implementations;
ten widgets remain separate UI artifacts.

Exactly 32 existing Windows **candidate** preferences change from Docker to
native. Six packaged full-stack services retain Docker preferences, and LLM
Vision now has a planned Docker broker architecture. Linux execution preference
behavior is unchanged; I2C/SPI have future native architecture plans only.
macOS preferences are advisory only, not new execution
declarations. Nine legacy proxy paths and four Linux-only hardware-deferred
execution declarations remain unmigrated by explicit scope choice.

### Earlier results

- All **45 repository tooling tests pass**, including new per-OS policy,
  completeness, independent companion, source-evidence, explicit unfinished
  implementation plans, eligibility-preservation and regeneration tests.
- All **68 package records** pass existing monorepo metadata validation.
- The existing Core selector parsed all **45 execution-option objects**.
  For all 58 packages, independent old/new projections show Linux and macOS
  plans unchanged, and Windows eligibility/reason codes unchanged. Only the
  intended 32 Windows preferences differ; no supported backend is newly chosen.
  The selector was loaded as a standalone pure module, not a running Core.
- Draft 2020-12 JSON Schema and the dependency-free validator accept all
  **58 updated reviews**. Malformed plans, missing work, false support claims and
  blocked packages claiming implemented backends are rejected independently of
  their architectural preferences.
- **330 pinned packaging/entrypoint SHA-256 inputs** cover all 58 packages.
  Both `Dockerfile` and the GPS package's lowercase `dockerfile` are included.
  These are static source inputs, not exhaustive runtime qualification.
- Regenerating all 58 manifests plus both reports is **byte-identical**.
- Scoped Ruff for the new policy/tests and modified validator/review generator
  passes. Existing unrelated test import-placement diagnostics are not waived
  or presented as a whole-repository lint pass.
- Independent comparison against the base commit confirms no change outside
  the review metadata and permitted preference deltas: versions, runtime
  blocks, platforms, capabilities, dependency edges, requirements, backend
  statuses and artifacts remain unchanged. The original older preservation
  baseline is retained too.

The first rtl_433 tooling run exposed its old test's shared Docker-preference
assertion. It now explicitly distinguishes native parent from Docker bridge,
while retaining every candidate-status, routing/auth prerequisite and service
dependency assertion. The new source-evidence test also caught the lowercase
GPS Dockerfile omission; the inventory now records that actual input.
An initial ad-hoc verifier used Windows' default text encoding and misread
UTF-8 units; rerunning with explicit UTF-8 proved there was no manifest unit
change. None of those initial failed checks is a passing attempt.

## Evidence and limits

The original blank recommendations conflated implementation readiness with
architecture. The user clarified that unfinished apps must also have a target
backend and a path to work across operating systems. The five former blanks
(Dyson, I2C, SPI, LLM Vision and Atmotube desktop paths) now carry explicit
per-OS implementation plans. All four implementation blocks remain in place;
Atmotube's execution options still contain Linux only. The predecessor review
metadata is recorded explicitly so regeneration cannot overwrite an unfamiliar
review while applying this correction.

Reproducible inputs/results:

- `docs/backend-preferences.json`
- `docs/deployment-review.json` (per-package choices and source hashes)
- `docs/deployment-review.md` (full OS matrix)
- `tests/test_backend_preferences.py`
- Local independent receipts (the earlier source-review receipt is retained):
  `C:/Users/KelFor3xWin/AppData/Local/Temp/opencode/backend-preference-compatibility-20261202.json`
  and `C:/Users/KelFor3xWin/AppData/Local/Temp/opencode/backend-preference-plans-compatibility-20261202.json`.
  The latter verifies all 58 current manifests, all 45 execution-option objects,
  and schema parity for eight malformed/false implementation-plan cases.
- Core selector SHA-256:
  `2c292513c68cc7647cc5f1b51b03ef214071c7e656101635a74efc6aaadb036c`

The monorepo workflow now runs the repository tooling tests and preservation
checker, but **these results are local, not a newly completed CI run**.
No app was launched, no device contacted, no native/Docker runtime migrated,
and no trust policy, signing, release or publication was changed.
Native preference is not proof of an executable, supported device, functioning
service chain or Chief admission. Legacy runtime migration remains separate.
