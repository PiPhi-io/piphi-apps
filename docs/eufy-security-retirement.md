# Eufy Security integration retirement

**Decision date:** 2026-11-29

## Decision

The monorepo package `piphi-network-eufy-security` is retired and its source
directory has been removed. It must not be restored, released, or represented
as supported without a new provider, legal, security, and governance review.

This decision does not modify the external registry or the historical
standalone repository. Delisting or archiving those resources is a separate
governance action.

## Reasons

- No documented, generally available Eufy Security provider interface was
  established for PiPhi.
- Eufy's public partner program describes Open API and MobileSDK integration as
  partner benefits, but PiPhi has no reviewed agreement, scopes, credentials,
  endpoint contract, regional model, or redistribution authorization.
- The known community clients are explicitly unofficial. They handle owner
  account credentials, challenge/2FA/captcha flows, cloud and push services,
  P2P transports, media, and consequential writes. Their open-source licenses
  do not authorize use of Eufy's services.
- The package repository exposed no detected license file while its manifest
  asserted `Apache-2.0`, leaving the package license unresolved.
- Home Assistant EufyHome concerns a different product/API surface and is not
  evidence of Eufy Security parity or authorization.

## Source history

Monorepo commit `6db7be4ec35dfb617dabec6f044e943fdff93b94`
imported standalone commit `010cec4174a536675201bedf4034ef50361c8854` via
`git subtree`. Commit `cdc52f972352e2eec3b995fda9775115409a0e0b`
then removed package-local CI/release workflows and added central app metadata.
The monorepo subtree was therefore the canonical post-migration source at
retirement; the standalone URL is retained only as historical provenance.

## Re-entry requirements

A replacement requires explicit approval plus all of:

1. provider-issued authorization naming PiPhi's permitted use and distribution;
2. a versioned, supported API/SDK contract with tenant, region, station, and
   device identity;
3. approved least-privilege read-only scopes and documented authentication;
4. resolved package and dependency licensing;
5. privacy, threat-model, recovery, simulator, and physical qualification
   evidence; and
6. a new registry and release review. Camera streams, locks, arm/disarm, alarms,
   sirens, and consequential writes require separate approval.
