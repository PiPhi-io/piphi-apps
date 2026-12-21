# PiPhi WebRTC widgets

Experimental independently installable dashboard widgets for PiPhi Network.

The first package is [`io.piphi.webrtc.camera`](./widgets/webrtc-camera), a
sandboxed camera card that negotiates WebRTC through the trusted PiPhi host. The
widget never receives camera credentials or an arbitrary signaling URL. It
includes optional playback audio, snapshot preview, digital zoom,
picture-in-picture, fullscreen, and reconnect controls.

## Development

Requires Node.js 22 or newer.

```bash
npm ci
npm run check
npm test
npm run build
npm run check:installed
npm run validate
npm run conformance
```

`npm run build` generates `package.source.json` and `assets/webrtc-camera.mjs`
from the nested manifest and widget source. Core selects the camera through
the required read-only `camera_stream` binding. The host brokers offers and
releases opaque session IDs. The legacy registry draft has zero rollout.

With Playwright and Chromium available locally (including via `NODE_PATH`),
run `npm run test:browser` for offline tests with mocked host and peer APIs.
For unsigned Core admission, run `python ../../../scripts/offline_widgets.py
<fresh-output-directory> --package io.piphi.webrtc.camera` with Core's Python
dependencies available.
