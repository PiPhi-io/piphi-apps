# Aqara hardening evidence boundary

This package adapts Home Assistant's config-flow, entity, coordinator, diagnostics, and IQS testing philosophy to PiPhi's runtime contract and Aqara's official cloud API. It does not claim Home Assistant certification.

## Simulator evidence

The network-disabled image harness first checks health and unauthenticated route denial with the image's default command and no peer mount. Only the subsequent configuration and replacement runs mount `tests/fake_api.py` read-only and inject `FakeAqaraTransport`. Their persistence and replay checks are simulator evidence. The production package excludes the simulator and rejects `PIPHI_AQARA_FAKE_API` whenever present. OAuth redirects require HTTPS in all environments.

The runtime exposes only `refresh`. Low-level client tests require a single fresh reading matching the requested device and resource or exact trait path and value. Confirmation compares wire fields before telemetry normalization. Resource integer `0` can match decimal text `"0"`; whitespace, boolean-to-number conversions and stringified containers cannot confirm a write. Trait values must match in type and value. Acknowledgements alone, including scene acknowledgements, cannot confirm an outcome. The client retries queries only.

## Live qualification

No live Aqara account or device was used. Region availability, tenant permissions, model coverage, account consent, real HTTP push delivery, and device behavior remain `unverified`. Production credentials and provider/legal authorization are outside simulator evidence.

## Consequential controls

All device and scene writes are disabled. Aqara's generic writable metadata is not accepted as a per-model authorization. Controls may return only through a reviewed model/resource/trait allowlist with exact bounds/enums and postcondition tests.

## Revocation

Aqara's supported OAuth documentation does not define a revocation endpoint. Removal deletes local credentials and subscriptions; users are directed to Aqara account controls for provider-side revocation. The runtime makes no undocumented revocation request.
