const ICE_GATHERING_TIMEOUT_MS = 8_000;
const RELEASE_TIMEOUT_MS = 2_000;

export class BrokeredWebRtcSession {
  constructor({ PeerConnection, exchangeOffer, closeSession, onTrack, includeAudio = false }) {
    if (typeof PeerConnection !== "function") throw new Error("WebRTC is not supported by this browser.");
    if (typeof exchangeOffer !== "function") throw new TypeError("exchangeOffer is required.");
    this.peer = new PeerConnection({ bundlePolicy: "max-bundle" });
    this.exchangeOffer = exchangeOffer;
    this.closeSession = closeSession;
    this.onTrack = onTrack;
    this.includeAudio = includeAudio;
    this.sessionId = undefined;
    this.closed = false;
    this.abort = new AbortController();
  }

  async start() {
    if (this.closed) throw new Error("Camera session is closed.");
    this.peer.addTransceiver("video", { direction: "recvonly" });
    if (this.includeAudio) this.peer.addTransceiver("audio", { direction: "recvonly" });
    this.peer.addEventListener("track", (event) => {
      const stream = event.streams?.[0];
      if (!this.closed && stream) this.onTrack?.(stream);
    });
    const offer = await this.peer.createOffer();
    if (this.closed) return;
    await this.peer.setLocalDescription(offer);
    await waitForIceGathering(this.peer, ICE_GATHERING_TIMEOUT_MS, this.abort.signal);
    if (this.closed) return;
    const localSdp = String(this.peer.localDescription?.sdp || "");
    if (!localSdp) throw new Error("Browser did not create a WebRTC offer.");
    const answer = await this.exchangeOffer({ sdp: localSdp, type: "offer", includeAudio: this.includeAudio });
    this.sessionId = typeof answer?.sessionId === "string" ? answer.sessionId.trim() : undefined;
    if (this.closed) return this.release();
    if (!this.sessionId || typeof answer.sdp !== "string" || !answer.sdp.trim()) {
      throw new Error("Camera broker returned an invalid WebRTC answer.");
    }
    await this.peer.setRemoteDescription({ type: "answer", sdp: answer.sdp });
    return { sessionId: this.sessionId, expiresAt: answer.expiresAt };
  }

  close() {
    if (!this.closed) {
      this.closed = true;
      this.abort.abort();
      this.peer.close();
    }
    return this.release();
  }

  release() {
    if (this.releasePromise) return this.releasePromise;
    // An outstanding offer can still supply an ID after local teardown.
    if (!this.sessionId) return Promise.resolve("no-session");
    // Core consumes ownership before the backend responds. Never retry this ID.
    this.releasePromise = this.releaseOnce();
    return this.releasePromise;
  }

  async releaseOnce() {
    let timer;
    try {
      const timeout = new Promise(resolve => {
        timer = setTimeout(resolve, RELEASE_TIMEOUT_MS);
      });
      const result = await Promise.race([this.closeSession({ sessionId: this.sessionId }), timeout]);
      if (result?.ok !== true) return "unresolved";
      this.sessionId = undefined;
      return "released";
    } catch {
      return "unresolved";
    } finally {
      clearTimeout(timer);
    }
  }
}

export async function waitForIceGathering(peer, timeoutMs = ICE_GATHERING_TIMEOUT_MS, signal) {
  if (signal?.aborted || peer.iceGatheringState === "complete") return;
  await new Promise((resolve) => {
    let timer;
    const done = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      peer.removeEventListener("icegatheringstatechange", changed);
      resolve();
    };
    const changed = () => { if (peer.iceGatheringState === "complete") done(); };
    peer.addEventListener("icegatheringstatechange", changed);
    signal?.addEventListener("abort", done, { once: true });
    timer = setTimeout(done, timeoutMs);
  });
}
