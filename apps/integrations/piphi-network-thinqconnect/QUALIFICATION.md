# Qualification status

Status: **unverified**.

Release qualification is deterministic, network-disabled, and simulator-only.
It verifies route authentication, account/device identity, initial refresh,
read-only root filesystem operation, non-root execution, restart identity,
bounded controls, postcondition readback, labels, and source-contract hashes.

It does **not** verify a live LG account, PAT issuance/revocation timing, country
eligibility, MQTT entitlements, API quotas, or any physical appliance model.
No Home Assistant certification is claimed. Live writes remain disabled until a
provider-authorized model/region fixture can be reviewed without changing the
preserved `unverified` qualification prematurely.
