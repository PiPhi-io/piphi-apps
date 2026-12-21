# Standalone widget ZIP check

From `piphi-apps`, use a Python environment with Core's widget dependencies
(Pydantic 2, packaging, cryptography). The sibling `PiPhi-Network-Core` checkout
provides the contract and archive verifier; set `PIPHI_CORE_ROOT` to override it.

```sh
python scripts/offline_widgets.py ../unsigned-widgets
python scripts/offline_widgets.py ../unsigned-awair --package io.piphi.awair-air-quality
python -m unittest discover -s tests -p test_offline_widgets.py
```

Use fresh output paths. The inventory command returns 1 if any selected package
is blocked and keeps successful pairs. Compare ZIP SHA-256 and sidecar bytes
between runs with the same sources and Core checkout. The ZIP contains
default-expanded `package.source.json` and declared checked-in JS/CSS with LF
line endings. It does not rebuild TypeScript. The sidecar records the measured
size and digest with null signing fields. Core checks archive extraction in a
temporary store. This does not qualify runtime behavior or publisher trust.

| Package | Offline input or blocker |
| --- | --- |
| `io.piphi.home-health` | Declarative source 0.1.2 |
| `io.piphi.whole-home-energy` | Declarative source 0.1.2 |
| `io.piphi.awair-air-quality` | Source and checked-in Awair bundle |
| `io.piphi.kasa-smart-home` | Source, both bundles and both stylesheets |
| `io.piphi.webrtc.camera` | Source and brokered camera bundle |
| `io.piphi.widget.calendar-agenda` | Source and read-only agenda bundle |
| `io.piphi.widget.vacuum-map` | Source and vacuum map bundle |
| `io.piphi.zigbee2mqtt-network-map` | SDK 0.6.1 source, topology bundle and stylesheet |

All eight remain `legacy-static`. A trusted publisher signature is a separate
release requirement. This check uses no signing key.
