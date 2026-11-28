# Qualification boundary

The automated suite is a **network-disabled simulator qualification**, not physical Tuya certification. It proves package contracts, LAN lifecycle behavior, optional cloud discovery/local-key-acquisition boundaries, redaction, identity stability, and fail-closed DPS writes with synthetic fixtures.

No real credentials or physical hardware were used. No model is certified. `qualification.status` remains `unverified`; marketplace `stable`, `100%`, `active`, and Bronze governance are unchanged.

Physical qualification must be a separate, human-approved activity recording manufacturer, exact model, firmware, protocol version, reviewed DPS mapping, LAN isolation, command verification/rollback, reconnect, key rotation, restart, and soak evidence. Until then, normal runtime entities expose read capabilities plus `refresh`; every consequential command fails closed.
