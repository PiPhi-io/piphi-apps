# PiPhi Calendar & Agenda Widget

A permissionless, read-only Widget SDK card for current and upcoming events.
It normalizes timed and all-day events, groups them in the host timezone, and
handles empty, loading, stale, offline, reconnecting, denied, and error states.

The installed package uses `package.source.json` and the checked-in
`assets/calendar-agenda.mjs` browser module. Bind the `agenda` slot to a
readable `calendar_events` JSON value: an event array, or an object with
`calendar_events` and an optional IANA `timezone`. Each event has a `start`,
optional `end`, `title` or `summary`, `calendar_name` and `location`. Date-only
ends are exclusive. A feed can contain events from several calendars.
No specific provider is verified. The imported SDK 0.4 manifest and capability
catalog are historical references.

```bash
npm ci
npm run build
npm test
python ../../../scripts/offline_widgets.py --package io.piphi.widget.calendar-agenda dist
```

The last command needs a sibling PiPhi-Network-Core checkout (or `PIPHI_CORE_ROOT`)
and its Python dependencies. Use a fresh output directory for each run.

The widget uses only the injected PiPhi host. It makes no network requests,
accesses no host storage, and requests no browser or host permissions.
