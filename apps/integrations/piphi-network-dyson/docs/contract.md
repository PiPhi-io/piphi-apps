# Dyson runtime contract

`GET /health` reports HTTP process liveness. Its metadata, `/diagnostics`
diagnostics and `/state` summary report `device_ready: false` with reason
`dyson_transport_unavailable`. Discovery and inventory are empty. The setup
schema is disabled and accepts no configuration.

`POST /config`, nonempty `/config/sync`, `/command` and `GET /state?refresh=true`
return HTTP 501 with `detail.error: dyson_transport_unavailable`. A rejected
snapshot cannot remove older entries or advance the accepted generation.

Both manual and managed cleanup require a trusted runtime token and container
scope with matching request headers. `POST /deconfigure` accepts `id`, `config_id`
or `configId` directly or inside Core's `config` object. All supplied IDs must
agree, including the path ID on `/deconfigure/{config_id}`. Removal is idempotent.
A full sync with explicit `configs: []` reconciles to an empty registry under
the Kit generation rules.
