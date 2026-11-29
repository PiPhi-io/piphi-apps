# Aqara hardening evidence boundary

This package adapts Home Assistant's config-flow, entity, coordinator, diagnostics, and IQS testing philosophy to PiPhi's runtime contract and Aqara's official cloud API. It does not claim Home Assistant certification.

## Simulator evidence

CI and release qualification use `FakeAqaraTransport` with a controlled clock, frozen synthetic envelopes, failure injection, no external network, and an exact scenario opt-in. This proves OAuth state/session handling, request signing, bounded retry and pagination, config/entity/state contracts, persistence, route authentication, redaction, read-only behavior, and restart restoration.

## Live qualification

No live Aqara account or device was used. Region availability, tenant permissions, model coverage, account consent, real HTTP push delivery, and device behavior remain `unverified`. Production credentials and provider/legal authorization are outside simulator evidence.

## Consequential controls

All device and scene writes are disabled. Aqara's generic writable metadata is not accepted as a per-model authorization. Controls may return only through a reviewed model/resource/trait allowlist with exact bounds/enums and postcondition tests.

## Revocation

Aqara's supported OAuth documentation does not define a revocation endpoint. Removal deletes local credentials and subscriptions; users are directed to Aqara account controls for provider-side revocation. The runtime makes no undocumented revocation request.
