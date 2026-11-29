# Qualification boundary

The automated release gate qualifies protocol normalization, authentication handling, TLS policy, SSRF/DNS-rebinding defenses, reconnect and notification reconciliation, runtime contracts, and the non-root/read-only image. It does **not** claim physical Shelly model or firmware qualification.

A later hardware record must identify exact model, hardware revision, firmware, auth mode, transport, component set, command results, reconnection behavior, and image digest. Gen1/CoIoT, battery sleepers, covers, climate, cameras, scripts, virtual components, BLE proxy/range extender, OTA, and arbitrary RPC remain excluded regardless of hardware evidence.
