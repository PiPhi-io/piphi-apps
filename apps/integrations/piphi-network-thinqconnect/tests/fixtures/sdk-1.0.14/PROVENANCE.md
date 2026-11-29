# ThinQ Connect SDK 1.0.14 fixtures

These network-disabled fixtures were frozen on 2026-11-28 against the official
`thinqconnect==1.0.14` API signatures and the public ThinQ Connect device-profile
property catalog linked from that package's PyPI metadata.

- Upstream SDK: `https://github.com/thinq-connect/pythinqconnect`
- PyPI wheel SHA-256: `51a72ebfc8e7212bacf80ce40547e56e61d481625b752051f7f68aa7163d1a89`
- Authority: LG ThinQ Connect SDK/API, not Home Assistant
- `simulator-ac.json` is synthetic and contains no customer or live-device data.
- Its mapping is certified only for deterministic simulator tests. It is not a
  provider/model qualification and must never enable live appliance writes.
