# Privacy notes

## Data handled

This integration sends caller-selected product and tariff codes to Octopus
Energy's public tariff endpoint. It does not request or accept an account API
key, account identifier, meter identifier, consumption, billing, or payment
data. Product and tariff codes select public prices and do not prove the
caller's household tariff agreement.

Account credential and endpoint-override fields are rejected by configuration.

## Data flow and retention

The runtime sends only the requests needed to discover devices, refresh state,
or execute an explicitly requested command. PiPhi installations control their
own configuration and retention. This integration does not introduce a separate
PiPhi-operated analytics or advertising data flow.

Refer to Octopus Energy's terms and privacy information for requests received by
its public API. Remove the integration configuration to stop new requests.

## Native Windows state

`PIPHI_OCTOPUS_STATE_PATH` selects the public configuration/last-good cache.
Windows creates a missing cache directory and temporary files with a protected
owner-only DACL **before** writing content. Existing directories and files must
already have that exact private DACL and current-process owner; inherited,
unknown, or broader ACLs are rejected, not repaired or adopted. Replacements
remain private and atomic. Reparse points, hard links, alternate streams and
network paths are rejected.

For a new installation, select a nonexistent cache directory directly under an
existing trusted local base directory (for example, `<base>/octopus/runtime.json`
with `octopus` absent). Missing multi-level ancestors are not created.

An old cache or existing directory with unknown permissions requires explicit
operator migration while the runtime is stopped. Keep the original untouched,
review its contents and ownership outside the runtime, and choose a new absent
cache directory. Reapply reviewed configuration through the authenticated
runtime when provider access is authorized, rather than silently copying or
adopting the old cache. Until then, an empty runtime makes no tariff requests.
POSIX caches retain their existing owner-only file-mode requirement.
