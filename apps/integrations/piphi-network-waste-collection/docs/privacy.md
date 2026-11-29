# Privacy

Schedules, labels, time zones, exceptions, and dates are supplied by the
homeowner and stored locally in the runtime data volume. The integration does
not contact a municipality, provider, scraper, or calendar service.

Diagnostics expose configuration IDs, stream counts, and the literal source
status `manual`; they do not expose waste labels, dates, recurrence details, or
raw persisted configuration. Telemetry contains evaluated schedule state and
is delivered only through the authenticated PiPhi runtime client.
