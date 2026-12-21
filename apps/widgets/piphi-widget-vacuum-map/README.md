# PiPhi Vacuum Map Widget

An interactive, capability-scoped Widget SDK card for robot-vacuum maps,
position, cleaning paths, rooms, battery, errors, and basic controls.

```bash
node build.mjs
node build.mjs --check
node --test test/*.test.mjs
```

`package.source.json` points to the checked-in browser module built offline with
Node 22 from `src/` and the original translation strings. Bind `vacuum_map`
first, then optional readings from the same vacuum. The SDK 0.6.1 injected host
provides state and command discovery. The widget performs no direct network access and
allow-lists `start`, `pause`, `return_home`, `locate`, and `clean_rooms`.
By default, press Clean rooms twice within ten seconds to confirm the selection.

Controls expire 120 seconds after the map timestamp. After a stale reading,
disconnect or denial, a newer map and successful command discovery are required.
Opening the stream alone cannot restore controls.

Run `node test/edge.mjs` with `playwright-core` available locally or via
`NODE_PATH`. It runs offline against installed headless Edge (or set
`CHROMIUM_PATH` to a Chromium executable) with a simulated Core host.
