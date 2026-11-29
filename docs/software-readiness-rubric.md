# PiPhi software readiness rubric

This repository uses the machine-readable
[`software-readiness-rubric.json`](software-readiness-rubric.json) to score the
release readiness of an integration or service. The rubric totals **100 points**:

| Category | Points |
| --- | ---: |
| Contract and capability | 20 |
| Lifecycle and recovery | 20 |
| Security and privacy | 15 |
| Test architecture | 15 |
| Runtime and supply chain | 15 |
| Operational evidence | 15 |

## Scoring rules

1. Every criterion is binary: award either all of its points or zero. Coverage
   percentages and test counts support a claim but never replace behavior-specific
   evidence.
2. A score is the sum of awarded criteria. `90` means software-release readiness,
   not protocol completeness or physical qualification.
3. Evidence must be reproducible and identify a repository path plus a test,
   command, immutable artifact digest, CI run, release, or reviewed change.
4. Source-only claims cannot earn `immutable_multiarch`, `sbom_provenance`,
   `exact_image_smoke`, `release_record`, or `registry_review` for an unpublished
   version. Planned evidence earns zero.
5. A security or lifecycle claim earns zero if its evidence demonstrates only a
   happy path. A category can score despite a zero criterion, but the omission
   must remain visible.
6. Re-score whenever runtime behavior, packaging, release infrastructure, or the
   registry artifact changes. Do not reuse evidence from a different image digest
   for exact-artifact criteria.

## Package-local evidence format

Each scored package stores `software-readiness.json` at its package root. It must:

- identify this rubric by `rubric_id` and `rubric_path`;
- record package ID/version, assessment date, and assessor;
- include `claimed_score` and one row for every rubric criterion;
- give each row `status` (`awarded` or `not_awarded`), `points`, and an `evidence`
  array of repository paths, test selectors, commands, URLs, or immutable digests;
- include `limitations` and a `qualification` object that separately records
  physical/live status;
- never count planned evidence or a mutable image tag.

An auditor recomputes the score from the canonical rubric rather than trusting
`claimed_score`, verifies every criterion ID and point value, and checks local
paths or immutable external references. Package tests should perform this
structural recomputation.

## Qualification boundary

This rubric evaluates software behavior, deterministic simulators/fixtures,
packaging, and released artifacts. It **does not** establish compatibility with a
physical device, RF/network environment, vendor account, cloud entitlement,
firmware/model matrix, or long-running field conditions. Those require a separate
human-approved physical/live qualification record. Marketplace governance remains
`qualification.status: unverified` until that record exists, regardless of this
score.
