# Piphi Network Llm Vision

> **Non-installable quarantine:** no authenticated media ingestion, provider
> execution, consent, queue, or retention pipeline is implemented. The service
> refuses configuration and commands and must not receive media or credentials.

Generated PiPhi sidecar runtime.

### Reviewed analysis boundary (reserved, unavailable)

`GET /contract` is credential-free and returns `installable: false`,
`ready: false`, `reviewed_analysis: null`. Neither job submission path exists.
Core must refuse capture for this runtime. The following is a qualification
requirement for a future worker, exercised only with simulated peers:

* Before capture and again before dispatch, Core requires this integration ID,
  its exact `runtime_id`, `ready: true`, `installable: true` and
  `reviewed_analysis: "vision.review.v1"`. No redirects or legacy POST retries.
* `POST /v2/vision/jobs` requires runtime authentication and `options.review`
  with `contract`, `core_job_id`, `provider_config_id`, `runtime_id`,
  `review_token`, `cloud_consent`, `provider_kind`,
  `model`, `data_residency`, `config_version`, and `config_mac`. The opaque
  Core review token is not authorization. No fallback is allowed.
* At execution, resolve exactly `options.provider_config_id`. Match runtime,
  revision and effective provider, model and residency. Require literal boolean
  consent matching cloud use. Verify `config_mac` as lowercase hex HMAC-SHA256
  with the runtime token over UTF-8 JSON of `["vision.review.v1","dispatch",
  [provider_config_id,review_without_config_mac,full_decrypted_config]]` using
  Python `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True)`.
  Use that same immutable configuration for the operation. A mismatch must
  reject before provider access (409 or failed queued job). Never log the key,
  configuration, or media.
* `GET /v2/vision/jobs/{id}` must return the requested `job.job_id` and echo the
  complete original binding as `job.review`. For completed work, `job.result`
  must identify the effective `provider_name` (provider kind), `model_name`
  and explicit `fallback_used: false`. Core rejects mismatches before event
  projection. The binding is internal and must never appear in public results.
* The original reviewed worker must confirm `DELETE /v2/vision/jobs/{id}` or
  `DELETE /v2/vision/events/by-job/{id}` with HTTP 204. Pending responses,
  missing evidence, or a changed worker leave remote cleanup unverified.

## Run locally

```bash
pdm install -G dev
pdm run uvicorn piphi_network_llm_vision.main:app --reload --port 4209
pdm run pytest
pdm run python scripts/validate.py
```

The runtime listens on port `4209` by default and exposes the common PiPhi runtime route contract:

- `GET /health`
- `GET /diagnostics`
- `POST /discover`
- `POST /config`
- `POST /config/sync`
- `POST /deconfigure`
- `POST /deconfigure/{config_id}`
- `GET /state`
- `GET /contract`
- `GET /entities`
- `GET /events`
- `POST /events/device/{config_id}/example`
- `POST /telemetry/example`
- `POST /telemetry/device/{config_id}/example`
- `POST /command`

## Capability coverage and sidecar boundary

`capability-catalog.json` inventories analysis jobs, provider routing, timeline
and memory features, queueing, recovery, privacy boundaries, and parent-consumed
capabilities. Every entry is classified as implemented, planned, or excluded.
Contract tests enforce that only implemented entries are advertised.

This package is an opt-in sidecar worker, not a camera integration. Camera
integrations and automations submit explicitly authorized brokered media; the
sidecar owns bounded analysis work, provider access, backpressure, and result
delivery. It does not create camera entities, expose provider secrets or raw
media, perform autonomous device control, or enable continuous surveillance.

## Manifest

`manifest.json` is a starter manifest. Before publishing, update:

- `image`
- `version`
- capabilities and commands
- config fields and identity fields
- entity metadata

## Docker

```bash
docker build -t docker.io/piphinetwork/piphi-network-llm-vision:0.1.1 .
docker run --rm -p 4209:4209 docker.io/piphinetwork/piphi-network-llm-vision:0.1.1
```
