# Qualification status

Status: **unverified**.

The release harness checks untouched startup and authentication separately
from a network-disabled run with a test-only peer. The peer supplies synthetic
SDK responses beneath the production `ThinQApiClient`. It exercises discovery,
status and profile mapping, refresh and replay. A control request must return
409 and leave synthetic state unchanged. This is a write rejection check,
not evidence of successful appliance control or post-write readback.

The image checks include a read-only root filesystem, non-root execution,
labels and source-contract hashes. Configuration is reapplied on restart.
Local adapter tests do not establish image qualification, autonomous restore,
vendor SDK compatibility or network transport behavior.

It does **not** verify a live LG account, PAT issuance/revocation timing, country
eligibility, MQTT entitlements, API quotas, or any physical appliance model.
No Home Assistant certification is claimed. Live writes remain disabled until a
provider-authorized model/region fixture can be reviewed without changing the
preserved `unverified` qualification prematurely.
