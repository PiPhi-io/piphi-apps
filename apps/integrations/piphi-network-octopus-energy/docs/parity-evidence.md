# Home Assistant philosophy parity evidence

This is package-local engineering evidence, not Home Assistant certification,
Home Assistant inclusion, live-provider qualification, or a PiPhi quality-tier
promotion. The marketplace remains **draft**, **0% rollout**, **active**,
**unrated**, and qualification **unverified**.

The runtime adopts applicable behavioral ideas: validate before setup, reject a
duplicate tariff/region, preserve the old entry on failed reconfiguration,
remove runtime data cleanly, restore last-good state after restart, represent
rate values as measurements rather than cumulative energy, and test UTC/local
DST behavior. PiPhi-specific evidence adds fail-closed route authentication,
bounded concurrency, atomic persistence, and immutable container verification.

The supported provider boundary is only Octopus's public
`standard-unit-rates` endpoint for an explicitly configured matching GB
single-register electricity product and tariff code. No account, agreement,
billing, smart-meter, consumption, standing-charge, gas, export, multi-register,
or tariff-switching claim is made.
