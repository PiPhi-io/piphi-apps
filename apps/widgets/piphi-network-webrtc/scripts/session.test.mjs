import assert from "node:assert/strict";
import test from "node:test";
import { BrokeredWebRtcSession } from "../widgets/webrtc-camera/src/webrtc-session.js";

for (const mode of ["ok", "negative", "missing", "reject", "timeout"]) {
  test(`close shares one bounded ${mode} outcome and retains unconfirmed IDs`, { timeout: 3500 }, async () => {
    const pending = Promise.withResolvers();
    let calls = 0;
    const session = new BrokeredWebRtcSession({
      PeerConnection: class extends EventTarget {
        iceGatheringState = "complete";
        localDescription = { sdp: "offer" };
        addTransceiver() {}
        createOffer() {}
        setLocalDescription() {}
        setRemoteDescription() {}
        close() {}
      },
      exchangeOffer: async () => ({ sessionId: "opaque", sdp: "answer" }),
      closeSession: () => { calls++; return pending.promise; },
    });
    await session.start();
    const first = session.close();
    const second = session.close();
    const retained = session.sessionId;
    if (mode === "reject") pending.reject(Error("failed"));
    else if (mode !== "timeout") pending.resolve(mode === "missing" ? undefined : { ok: mode === "ok" });
    const expected = mode === "ok" ? "released" : "unresolved";
    assert.deepEqual(await Promise.all([first, second]), [expected, expected]);
    assert.equal(retained, "opaque");
    pending.resolve({ ok: true });
    assert.equal(await session.close(), expected);
    assert.equal(calls, 1);
    assert.equal(session.sessionId, mode === "ok" ? undefined : "opaque");
  });
}

test("a late broker response releases the session without reviving a closed peer", async () => {
  const pending = Promise.withResolvers();
  const opened = Promise.withResolvers();
  const released = [];
  class Peer extends EventTarget {
    iceGatheringState = "complete";
    localDescription = { sdp: "offer" };
    addTransceiver() {}
    createOffer() { return this.localDescription; }
    setLocalDescription() {}
    setRemoteDescription() { this.applied = true; }
    close() {}
  }
  const session = new BrokeredWebRtcSession({
    PeerConnection: Peer,
    exchangeOffer: () => { opened.resolve(); return pending.promise; },
    closeSession: ({ sessionId }) => released.push(sessionId),
  });
  const start = session.start();
  await opened.promise;
  await session.close();
  pending.resolve({ sdp: "answer", sessionId: "late" });
  await start;
  await session.close();
  assert.deepEqual(released, ["late"]);
  assert.equal(session.peer.applied, undefined);
});
