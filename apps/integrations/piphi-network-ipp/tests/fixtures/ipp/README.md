# IPP response fixtures

These files model anonymized `Get-Printer-Attributes` responses and are parsed
through `aioipp` in tests. `full.json` follows the fixture shape used by the
pinned Home Assistant IPP integration; the other files are synthetic contract
edge cases.

When adding a response from another printer:

1. Retain the attribute names and value shapes reported by the printer.
2. Replace addresses, hostnames, UUIDs, serial numbers, locations, and free-form
   text with stable synthetic values.
3. Remove credentials and unrelated identifying metadata.
4. Add an assertion for the behavior the fixture contributes; do not snapshot
   unknown vendor fields without a contract reason.

The deterministic HTTP server tests remain the transport-level check. Fixture
tests cover printer variation, optional attributes, state transitions, and
typed failures without requiring physical hardware in CI.
