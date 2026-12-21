import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import source from "../package.source.json" with { type: "json" };

const { chromium } = createRequire(import.meta.url)("playwright");
const [widget] = source.widgets;
const content = await readFile(new URL(`../${widget.entry}`, import.meta.url), "utf8");

test("installed camera in offline Chromium", async (t) => {
  assert.deepEqual(widget.permissions, ["camera", "fullscreen"]);
  assert.deepEqual(widget.binding_slots[0].capability_requirements, ["camera_stream"]);
  assert.deepEqual(widget.binding_slots[0].binding_modes, ["read"]);
  const browser = await chromium.launch();
  t.after(() => browser.close());
  for (const mode of ["live", "manual", "denied", "unsupported", "invalid", "remote-error",
    "broker-error", "late", "ice", "closing", "no-fullscreen", "play-error", "ready-error",
    "close-error", "close-timeout", "close-negative"]) {
    await t.test(mode, async (t) => {
      const page = await browser.newPage({ offline: true, viewport: { width: 380, height: 400 } });
      t.after(() => page.close());
      page.setDefaultTimeout(5000);
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      page.on("request", request => errors.push(request.url()));
      await page.setContent('<div id="piphi-widget-root"></div>');
      await page.evaluate(({ mode, widget }) => {
        const log = window.log = { offers: [], released: [], peers: [], plays: 0 };
        const pending = Promise.withResolvers();
        window.resume = pending.resolve;
        window.hide = () => window.dispatchEvent(new Event("pagehide"));
        window.PiPhiWidgetHost = {
          getContext: async () => ({ localization: { direction: "rtl" } }),
          getSettings: async () => ({ autoplay: mode !== "manual", include_audio: mode === "live",
            title: "<img src=x>", camera: "untrusted" }),
          listPermissions: async () => mode === "denied" ? ["fullscreen"] :
            mode === "no-fullscreen" ? ["camera"] : widget.permissions,
          translate: async key => widget.translations.ar[key],
          ready: async ({ height }) => {
            log.height = height;
            if (mode === "ready-error") throw Error("cannot mount");
          },
          openCameraSession: async offer => {
            log.offers.push(offer);
            if (mode === "late") await pending.promise;
            if (mode === "broker-error") throw Error("Failed https://example.invalid/private");
            return { sessionId: `id-${log.offers.length}`, sdp: mode === "invalid" ? "" : "answer" };
          },
          closeCameraSession: async id => {
            log.released.push(id);
            if (mode === "closing" || mode === "close-timeout") await pending.promise;
            if (mode === "close-error") throw Error("failed");
            return { ok: mode !== "close-negative" };
          },
        };
        Element.prototype.requestFullscreen = async () => { log.fullscreen = true; };
        HTMLMediaElement.prototype.play = async () => {
          log.plays++;
          if (mode === "play-error") throw Error("playback blocked");
        };
        window.RTCPeerConnection = mode === "unsupported" ? undefined : class extends EventTarget {
          iceGatheringState = mode === "ice" ? "gathering" : "complete";
          constructor() {
            super();
            this.record = { tracks: [], closes: 0 };
            log.peers.push(this.record);
            window.peer = this;
          }
          addTransceiver(kind, { direction }) { this.record.tracks.push([kind, direction]); }
          async createOffer() { return { type: "offer", sdp: "local" }; }
          async setLocalDescription(offer) { this.localDescription = offer; }
          async setRemoteDescription(answer) {
            this.record.answer = answer;
            if (mode === "remote-error") throw Error("bad SDP");
            this.track();
          }
          track() { this.dispatchEvent(Object.assign(new Event("track"), { streams: [new MediaStream()] })); }
          close() { this.record.closes++; }
        };
      }, { mode, widget });
      await page.addScriptTag({ type: "module", content });
      await page.waitForFunction(() => log.height === 360);
      const button = action => page.locator(`[data-action="${action}"]`);
      const state = name => page.locator(`.status[data-state="${name}"]`).waitFor();
      assert.equal(await page.textContent("h2"), "<img src=x>");
      assert.equal(await page.getAttribute("main", "dir"), "rtl");
      if (mode === "manual") {
        assert.equal(await page.evaluate(() => log.peers.length), 0);
        await button("reconnect").click();
      }
      if (mode === "ready-error") {
        await page.evaluate(() => {
          document.querySelector('[data-action="zoom"]').click();
          document.querySelector('[data-action="reconnect"]').click();
        });
        assert.equal(await button("zoom").textContent(), "1×");
        assert.equal(await page.evaluate(() => log.offers.length), 0);
        assert.deepEqual(errors, []);
        return;
      }
      const closingFailed = mode.startsWith("close-");
      if (["live", "manual", "closing", "no-fullscreen"].includes(mode) || closingFailed) {
        await state("live");
        assert.equal(await page.textContent(".status-text"), widget.translations.ar["widget.live"]);
        assert.equal(await page.evaluate(() => document.querySelector("video").muted), true);
        if (closingFailed) {
          await button("reconnect").click();
          await state("unresolved");
          assert.equal(await button("reconnect").isDisabled(), true);
          await button("reconnect").dispatchEvent("click");
          assert.equal(await page.evaluate(() => log.offers.length), 1);
        } else if (mode === "no-fullscreen" || mode === "live") {
          await button("fullscreen").dispatchEvent("click");
          assert.equal(await button("fullscreen").isHidden(), mode === "no-fullscreen");
          assert.equal(await page.evaluate(() => !!log.fullscreen), mode === "live");
        }
        if (mode === "live") {
          await button("audio").click();
          assert.equal(await page.evaluate(() => document.querySelector("video").muted), false);
          await button("zoom").click();
          assert.equal(await button("zoom").textContent(), "1.5×");
          await button("snapshot").click();
          assert.equal(await page.textContent(".message"), widget.translations.ar["widget.snapshotUnavailable"]);
          await page.evaluate(async () => {
            for (let i = 0; i < 50; i++) {
              const button = document.querySelector('[data-action="reconnect"]');
              button.click();
              button.click();
              while (button.disabled) await new Promise(resolve => setTimeout(resolve, 0));
            }
          });
        } else if (mode === "closing") await button("reconnect").click();
      } else if (mode === "denied") await state("denied");
      else if (mode === "late") await page.waitForFunction(() => log.offers.length === 1);
      else if (mode === "ice") await page.waitForFunction(() => window.peer?.localDescription);
      else {
        if (mode === "play-error") {
          await page.waitForFunction(() => log.plays === 1);
          assert.equal(await page.locator(".status").getAttribute("data-state"), "error");
          assert.deepEqual(await page.evaluate(() => log.released), ["id-1"]);
        }
        await state("error");
        assert.doesNotMatch(await page.textContent(".message"), /private/);
      }
      const result = await page.evaluate(async () => {
        hide();
        hide();
        resume();
        await new Promise(resolve => setTimeout(resolve, 0));
        window.peer?.track();
        document.querySelector('[data-action="reconnect"]').click();
        return { ...log, detached: document.querySelector("video").srcObject === null };
      });
      const sessions = mode === "live" ? 51 : ["denied", "unsupported"].includes(mode) ? 0 : 1;
      assert.equal(result.peers.length, sessions);
      assert.equal(result.offers.length, mode === "ice" ? 0 : sessions);
      assert.equal(result.detached, true);
      assert.equal(result.plays, closingFailed || ["live", "manual", "closing", "no-fullscreen", "play-error"].includes(mode) ? sessions : 0);
      assert.deepEqual(result.released, mode === "broker-error" ? [] : result.offers.map((_, i) => `id-${i + 1}`));
      for (const offer of result.offers) {
        assert.deepEqual(offer, { type: "offer", sdp: "local", includeAudio: mode === "live" });
      }
      for (const peer of result.peers) {
        assert.equal(peer.closes, 1);
        assert.deepEqual(peer.tracks, mode === "live"
          ? [["video", "recvonly"], ["audio", "recvonly"]] : [["video", "recvonly"]]);
        if (mode === "late") assert.equal(peer.answer, undefined);
      }
      assert.deepEqual(errors, []);
    });
  }
});
