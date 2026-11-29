# Manual schedule contract

## Product boundary

- Integration ID: `piphi-network-waste-collection`
- Source: homeowner-maintained local configuration
- Calendar model: all-day dates in one configured IANA time zone
- Stream identity: `<config_id>:<stable_stream_id>`
- Provider access, calendar import, municipality lookup, and scraping: none

`weekly` recurrence with interval `1` is weekly and interval `2` is
fortnightly. `monthly` recurrence retains the start day. If that day does not
exist in a month, the runtime skips that month rather than inventing a date.
One-off dates are merged with recurrence. A `skip` exception removes its date;
a `reschedule` exception replaces it.

At a controlled instant, `next_collection_date` is the earliest configured
date on or after the local day and `previous_collection_date` is the latest
date strictly before it. The whole local day remains current across DST
transitions. When no future date exists, next-date fields are omitted and
`schedule_stale=true`.
