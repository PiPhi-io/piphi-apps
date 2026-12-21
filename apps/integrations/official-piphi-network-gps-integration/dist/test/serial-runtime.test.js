import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { IncomingMessage, ServerResponse } from "node:http";
import { Socket } from "node:net";
import { app } from "../server.js";
import { buildRmcSentence, buildGsaSentence, createUtcDateWithOffset, SerialPeer } from "./gps-fixture-helpers.js";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { configureGPSDevice, deconfigureGPSDevice, GPS, getGPSerialPort, getGPSDevicePaths, refreshGPSDevice, scoreGPSPort, setGPSTestHooksForTests, } from "../lib/gps.js";
import { loadPersistedConfigs } from "../lib/persistence.js";
import { getActiveConfigs, getHealthSummary, getRecentEvents, getRuntimeSnapshot, resetRuntimeForTests } from "../lib/runtime.js";
import { restoreRuntimeConfigs } from "../lib/startup.js";
class RecoveringSerial extends EventEmitter {
    isOpen = false;
    attempts = 0;
    pipe(destination) {
        return destination;
    }
    open(callback) {
        this.attempts += 1;
        if (this.attempts === 1) {
            callback(new Error("receiver unplugged"));
            return;
        }
        this.isOpen = true;
        callback(null);
    }
    close(callback) {
        this.isOpen = false;
        callback(null);
    }
}
const originalEnv = { ...process.env };
const temporaryDirectories = [];
test.afterEach(async () => {
    for (const gps of Object.values(GPS.gpsSerialPortMap))
        await gps.deconfigure();
    setGPSTestHooksForTests(null);
    await Promise.all(temporaryDirectories.splice(0).map((path) => rm(path, { recursive: true, force: true })));
    process.env = { ...originalEnv };
    resetRuntimeForTests();
});
async function postGPS(payload, route, headers = {}) {
    const body = Buffer.from(JSON.stringify(payload));
    const req = new IncomingMessage(new Socket());
    req.method = "POST";
    req.url = route;
    req.headers = { "content-type": "application/json", "content-length": String(body.length), ...headers };
    const res = new ServerResponse(req);
    const result = new Promise((resolve) => {
        res.end = (chunk) => {
            resolve({ status: res.statusCode, body: JSON.parse(String(chunk)) });
            return res;
        };
    });
    app(req, res);
    req.push(body);
    req.push(null);
    return result;
}
function postRemoval(payload, headers = {}, query = "") {
    return postGPS(payload, `/deconfigure${query}`, headers);
}
async function serialSiblings() {
    const directory = await mkdtemp(join(tmpdir(), "piphi-gps-siblings-"));
    temporaryDirectories.push(directory);
    process.env.PIPHI_GPS_CONFIG_PATH = join(directory, "configs.json");
    const peers = [new SerialPeer(), new SerialPeer()];
    setGPSTestHooksForTests({
        getGPSDevicePaths: async () => [],
        createSerialConnection: (path) => peers[path === "COM1" ? 0 : 1],
    });
    for (const i of [1, 2]) {
        await configureGPSDevice({
            path: `COM${i}`, config_id: `cfg${i}`, device_id: `dev${i}`, receiver_id: `rx${i}`,
            container_id: "container", integration_id: "integration",
        });
    }
    return peers;
}
test("nested deconfigure without a path cannot close all serial siblings", async () => {
    const peers = await serialSiblings();
    const result = await postRemoval({ config_id: "cfg1", config: { id: "cfg1" } });
    assert.deepEqual(peers.map((peer) => peer.isOpen), [true, true]);
    assert.equal(result.status, 400);
    assert.equal(getActiveConfigs().length, 2);
});
test("deconfigure validates every selector before closing, persisting or removing a sibling", async () => {
    const peers = await serialSiblings();
    const before = getActiveConfigs();
    const saved = await readFile(process.env.PIPHI_GPS_CONFIG_PATH, "utf8");
    const config = { id: "cfg1", config_id: "cfg1", path: "COM1" };
    const core = { config_id: "cfg1", config };
    for (const invalid of [
        {}, { config: {} }, { config: { path: "COM1" } }, { id: "cfg1" },
        { ...core, id: "cfg2" }, { ...core, configId: "cfg2" }, { ...core, path: "COM2" },
        { ...core, config_id: null }, { ...core, config_id: " cfg1" },
        { ...core, config: { ...config, config_id: "cfg2" } },
        { ...core, config: { ...config, id: "cfg2" } },
        { ...core, config: { ...config, path: "COM2" } },
        { ...core, config: { ...config, path: "COM3" } },
        { ...core, config: { ...config, integration_id: "other" } },
        { ...core, container_id: "other" }, { ...core, device_id: "dev2" },
        { ...core, configs: [] }, { id: "unknown", path: "COM1" },
    ]) {
        assert.equal((await postRemoval(invalid)).status, 400, JSON.stringify(invalid));
    }
    assert.equal((await postRemoval(core, { "x-container-id": "other" })).status, 400);
    assert.equal((await postRemoval(core, { "x-integration-id": "other" })).status, 400);
    assert.equal((await postRemoval(core, {}, "?path=COM2")).status, 400);
    process.env.PIPHI_CONTAINER_ID = "other";
    assert.equal((await postRemoval(core)).status, 400);
    process.env.PIPHI_CONTAINER_ID = "container";
    process.env.PIPHI_INTEGRATION_ID = "other";
    assert.equal((await postRemoval(core)).status, 400);
    process.env.PIPHI_INTEGRATION_ID = "integration";
    await assert.rejects(deconfigureGPSDevice());
    await assert.rejects(deconfigureGPSDevice({ config: { id: "cfg1" } }));
    await assert.rejects(deconfigureGPSDevice({ id: "cfg2", path: "COM1" }));
    const missing = await postRemoval({ id: "dev2", config: { id: "dev2", path: "COM3" } });
    assert.equal(missing.body.removed_count, 0);
    assert.deepEqual(getActiveConfigs(), before);
    assert.deepEqual(peers.map((peer) => peer.isOpen), [true, true]);
    assert.equal(await readFile(process.env.PIPHI_GPS_CONFIG_PATH, "utf8"), saved);
    const removed = await postRemoval(core, { "x-container-id": "container" });
    assert.deepEqual(removed.body, { ok: true, configId: "cfg1", removed: true, removed_count: 1 });
    assert.deepEqual(peers.map((peer) => peer.isOpen), [false, true]);
    assert.deepEqual(getActiveConfigs(), before.slice(1));
    assert.deepEqual((await loadPersistedConfigs()).map((item) => item.configId), ["cfg2"]);
    assert.equal((await postRemoval(core)).body.removed_count, 0);
    assert.equal((await postRemoval({ id: "cfg2", config: { id: "cfg2", path: "COM2" } })).body.removed_count, 1);
});
test("a config move cannot take an occupied sibling path or device identity", async () => {
    const peers = await serialSiblings();
    await assert.rejects(configureGPSDevice({ path: "COM2", config_id: "cfg1", device_id: "dev2" }));
    await assert.rejects(configureGPSDevice({ path: "COM3", config_id: "cfg1", device_id: "dev2" }));
    assert.deepEqual(getActiveConfigs().map((item) => item.configId), ["cfg1", "cfg2"]);
    assert.deepEqual(peers.map((peer) => peer.isOpen), [true, true]);
    await deconfigureGPSDevice({ config_id: "cfg2", path: "COM2" });
    await configureGPSDevice({ path: "COM2", device_id: "dev2" });
    assert.equal((await postRemoval({ path: "COM2" })).body.removed_count, 1);
    assert.deepEqual(peers.map((peer) => peer.isOpen), [true, false]);
    assert.equal((await postRemoval({ id: "cfg1", path: "COM1" })).body.removed_count, 1);
});
for (const device_id of ["dev1", "replacement"]) {
    test(`sync moves a config once and retires the old serial owner (${device_id})`, async () => {
        const [old, sibling] = await serialSiblings();
        const previous = (await getGPSerialPort("COM1"));
        const replacement = new SerialPeer();
        setGPSTestHooksForTests({
            getGPSDevicePaths: async () => [],
            createSerialConnection: () => replacement,
        });
        const scope = { container_id: "container", integration_id: "integration" };
        const sync = await postGPS({ ...scope, generation: 5, configs: [
                { ...scope, config_id: "cfg1", path: "COM3", device_id, receiver_id: "rx1" },
                { ...scope, id: "cfg2", path: "COM2", device_id: "dev2", receiver_id: "rx2" },
            ] }, "/config/sync");
        assert.equal(sync.status, 200);
        assert.equal(old?.isOpen, false);
        assert.equal(sibling?.isOpen, true);
        assert.equal(replacement.isOpen, true);
        assert.equal(await getGPSerialPort("COM1"), undefined);
        assert.equal(previous.freshnessTimer, null);
        assert.equal(previous.parser.listenerCount("data"), 0);
        assert.equal(old?.listenerCount("data"), 0);
        old?.emit("close");
        old?.emit("error", new Error("late error"));
        assert.equal(previous.reconnectTimer, null);
        assert.deepEqual((await loadPersistedConfigs()).map((item) => item.path).sort(), ["COM2", "COM3"]);
        assert.deepEqual(Object.keys(getRuntimeSnapshot().devices).sort(), [device_id, "dev2"].sort());
        await deconfigureGPSDevice({ config_id: "cfg1", path: "COM3", receiver_id: "rx1" });
        assert.equal(replacement.isOpen, false);
        assert.equal(sibling?.isOpen, true);
    });
}
test("receiver aliases match the manifest identity independently of the device ID", async () => {
    const peers = await serialSiblings();
    const config = { id: "cfg1", path: "COM1", device_id: "dev1" };
    for (const receiver_id of ["dev1", "rx2", "", null]) {
        assert.equal((await postRemoval({ config: { ...config, receiver_id } })).status, 400);
    }
    assert.equal((await postRemoval({ receiverId: "rx2", config: { ...config, receiver_id: "rx1" } })).status, 400);
    assert.deepEqual(peers.map((peer) => peer.isOpen), [true, true]);
    const stored = await loadPersistedConfigs();
    assert.equal(stored[0]?.receiverId, "rx1");
    assert.equal((await postRemoval({ receiverId: "rx1", config: { ...config, receiver_id: "rx1" } })).body.removed_count, 1);
});
test("an invalid sync identity cannot move either sibling before rejection", async () => {
    const peers = await serialSiblings();
    const before = await loadPersistedConfigs();
    for (const conflict of [
        { id: "cfg1" }, { path: "COM3" }, { receiverId: "other" }, { config_id: "other" },
    ]) {
        const result = await postGPS({ configs: [
                { id: "cfg1", path: "COM3", receiver_id: "rx1", device_id: "dev1" },
                { id: "cfg2", path: "COM2", receiver_id: "rx2", device_id: "dev2", ...conflict },
            ] }, "/config/sync");
        assert.equal(result.status, 400);
        assert.deepEqual(peers.map((peer) => peer.isOpen), [true, true]);
        assert.deepEqual(await loadPersistedConfigs(), before);
    }
});
test("concurrent exact removals serialize writes and replay only once", async () => {
    const peers = await serialSiblings();
    const first = { path: "COM1", config_id: "cfg1" };
    const results = await Promise.all([
        deconfigureGPSDevice(first), deconfigureGPSDevice(first),
        deconfigureGPSDevice({ path: "COM2", config_id: "cfg2" }),
    ]);
    assert.deepEqual(results.map((result) => result.removed), [1, 0, 1]);
    assert.deepEqual(peers.map((peer) => peer.isOpen), [false, false]);
    assert.deepEqual(await loadPersistedConfigs(), []);
    assert.deepEqual(getRuntimeSnapshot().devices, {});
});
test("failed removal persistence retains a stopped owner for exact retry without reopening", async () => {
    const peers = await serialSiblings();
    const target = { config_id: "cfg1", path: "COM1" };
    const saved = process.env.PIPHI_GPS_CONFIG_PATH;
    process.env.PIPHI_GPS_CONFIG_PATH = join(saved, "blocked");
    try {
        await assert.rejects(deconfigureGPSDevice(target));
    }
    finally {
        process.env.PIPHI_GPS_CONFIG_PATH = saved;
    }
    assert.deepEqual(peers.map((peer) => peer.isOpen), [false, true]);
    assert.equal(getActiveConfigs().length, 2);
    assert.equal((await loadPersistedConfigs()).length, 2);
    await assert.rejects(configureGPSDevice({ ...target, device_id: "dev1", receiver_id: "rx1" }));
    assert.equal(peers[0]?.isOpen, false);
    assert.equal((await deconfigureGPSDevice(target)).removed, 1);
    assert.equal(await getGPSerialPort("COM1"), undefined);
    assert.deepEqual((await loadPersistedConfigs()).map((item) => item.configId), ["cfg2"]);
    assert.equal(getRecentEvents().filter((item) => item.type === "gps_deconfigured").length, 1);
});
async function retryReplacement(device_id) {
    const peers = await serialSiblings();
    const sibling = getActiveConfigs().find((item) => item.configId === "cfg2");
    const replacement = new SerialPeer();
    const created = [];
    setGPSTestHooksForTests({
        getGPSDevicePaths: async () => [],
        createSerialConnection(path) { created.push(path); return replacement; },
    });
    const target = { config_id: "cfg1", path: "COM3", receiver_id: "rx1", device_id };
    const request = { generation: 6, configs: [
            target, { id: "cfg2", path: "COM2", receiver_id: "rx2", device_id: "dev2" },
        ] };
    const saved = process.env.PIPHI_GPS_CONFIG_PATH;
    process.env.PIPHI_GPS_CONFIG_PATH = join(saved, "blocked");
    try {
        const failed = await postGPS(request, "/config/sync");
        assert.equal(failed.status, 503);
        assert.equal(failed.body.retryable, true);
        assert.equal(failed.body.ok, false);
    }
    finally {
        process.env.PIPHI_GPS_CONFIG_PATH = saved;
    }
    assert.deepEqual(peers.map((peer) => peer.isOpen), [false, true]);
    for (const change of [
        { path: "COM1" }, { path: "COM4" }, { receiver_id: "other" }, { device_id: "other" },
        { container_id: "other" }, { integration_id: "other" },
    ])
        await assert.rejects(configureGPSDevice({ ...target, ...change }));
    assert.deepEqual(created, []);
    assert.deepEqual(getActiveConfigs().find((item) => item.configId === "cfg2"), sibling);
    assert.equal((await postGPS(request, "/config/sync")).body.ok, true);
    assert.deepEqual(created, ["COM3"]);
    assert.equal(replacement.isOpen, true);
    assert.equal(await getGPSerialPort("COM1"), undefined);
    assert.equal(peers[1]?.isOpen, true);
    assert.equal((await getGPSerialPort("COM2"))?.serialPort, peers[1]);
    assert.equal((await getGPSerialPort("COM3"))?.context.deviceId, device_id);
    assert.deepEqual((await loadPersistedConfigs()).map((item) => item.path).sort(), ["COM2", "COM3"]);
}
for (const device of ["dev1", "next"]) {
    test(`only the exact replacement can resume sync after persistence fails (${device})`, () => retryReplacement(device));
}
test("initial serial open cannot block removal or report a late successful configuration", async () => {
    await serialSiblings();
    const peer = new SerialPeer();
    let complete;
    const opening = new Promise((resolve) => {
        peer.open = (callback) => { complete = callback; resolve(); };
    });
    setGPSTestHooksForTests({ getGPSDevicePaths: async () => [], createSerialConnection: () => peer });
    const target = { path: "COM3", config_id: "cfg3" };
    const pending = assert.rejects(configureGPSDevice(target), /superseded/);
    await opening;
    const removal = postRemoval(target);
    try {
        const result = await Promise.race([removal, new Promise((resolve) => setTimeout(() => resolve(null), 500))]);
        assert.equal(result?.status, 503);
        assert.equal(result?.body.ok, false);
    }
    finally {
        peer.isOpen = true;
        complete(null);
        await pending;
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(peer.isOpen, false);
    assert.equal((await deconfigureGPSDevice(target)).removed, 1);
    assert.equal(getRecentEvents().find((item) => item.device_id === "COM3")?.type, "gps_deconfigured");
    assert.equal((await loadPersistedConfigs()).length, 2);
});
async function lateReconnect(failClose) {
    const peers = await serialSiblings();
    const peer = peers[0];
    const gps = (await getGPSerialPort("COM1"));
    peer.isOpen = false;
    let complete;
    peer.open = (callback) => { complete = callback; };
    const pending = gps.connectWithRecovery();
    const target = { config_id: "cfg1", path: "COM1" };
    const close = peer.close.bind(peer);
    if (failClose)
        peer.close = (callback) => callback(new Error("private driver failure"));
    const result = await postRemoval(target);
    try {
        peer.isOpen = true;
        complete(null);
        await pending;
        assert.equal(await getGPSerialPort("COM1"), gps);
        assert.equal(result.status, 503);
        assert.equal(result.body.retryable, true);
        assert.equal(peer.isOpen, failClose);
        assert.equal(getRecentEvents().some((item) => item.type === "gps_deconfigured"), false);
        if (failClose) {
            assert.ok(getRuntimeSnapshot().lastError);
            assert.equal(JSON.stringify(getRuntimeSnapshot()).includes("private driver failure"), false);
            const failed = await postRemoval(target);
            assert.equal(failed.status, 503);
            assert.equal(failed.body.ok, false);
        }
    }
    finally {
        peer.close = close;
    }
    assert.equal((await deconfigureGPSDevice(target)).removed, 1);
    assert.equal(peer.isOpen, false);
    assert.equal(peers[1]?.isOpen, true);
    assert.equal(await getGPSerialPort("COM1"), undefined);
    assert.equal(gps.reconnectTimer, null);
}
for (const failClose of [false, true]) {
    test(`late reconnect keeps an exact cleanup target until closed (failure=${failClose})`, () => lateReconnect(failClose));
}
test("stalled close returns a retryable result without issuing duplicate closes", async () => {
    const peers = await serialSiblings();
    const peer = peers[0];
    const target = { config_id: "cfg1", path: "COM1" };
    const close = peer.close.bind(peer);
    let calls = 0;
    let finish;
    peer.close = (callback) => { calls++; finish = callback; };
    const removal = postRemoval(target);
    try {
        const result = await Promise.race([removal, new Promise((resolve) => setTimeout(() => resolve(null), 1500))]);
        assert.equal(result?.status, 503);
        assert.equal((await postRemoval(target)).status, 503);
        assert.equal(calls, 1);
        assert.equal(peers[1]?.isOpen, true);
    }
    finally {
        peer.close = close;
        peer.isOpen = false;
        finish(null);
        await removal;
    }
    assert.equal((await postRemoval(target)).body.removed_count, 1);
});
test("serial reconnect uses bounded retry and recovers after unplug", async () => {
    const directory = await mkdtemp(join(tmpdir(), "piphi-gps-recovery-"));
    temporaryDirectories.push(directory);
    const serial = new RecoveringSerial();
    process.env.PIPHI_GPS_CONFIG_PATH = join(directory, "configs.json");
    process.env.GPS_RECONNECT_BASE_MS = "10";
    process.env.GPS_RECONNECT_MAX_MS = "20";
    setGPSTestHooksForTests({ getGPSDevicePaths: async () => [], createSerialConnection: () => serial });
    await configureGPSDevice({ path: "/dev/ttyUSB-recovery", device_id: "receiver-recovery" });
    await new Promise((resolve) => setTimeout(resolve, 30));
    const state = getRuntimeSnapshot();
    assert.equal(serial.attempts, 2);
    assert.equal(state.devices["receiver-recovery"]?.connected, true);
});
test("legacy selectors cannot construct or enumerate serial ports", async () => {
    const calls = [];
    setGPSTestHooksForTests({
        getGPSDevicePaths: async () => { calls.push("list"); return []; },
        createSerialConnection: (path) => { calls.push(path); throw new Error("unexpected serial access"); },
    });
    for (const config of [
        { path: "simulation://receiver" }, { path: " SIMULATION://receiver " },
        { path: "mock://receiver" }, { path: "/dev/ttyUSB0", simulation: true },
        { path: "COM4", simulationMode: "true" },
    ])
        await assert.rejects(configureGPSDevice(config), /simulation|serial path/i);
    for (const value of ["true", "false", ""]) {
        process.env.GPS_SIMULATION_MODE = value;
        await assert.rejects(getGPSDevicePaths(), /simulation/i);
        await assert.rejects(configureGPSDevice({ path: "COM4" }), /simulation/i);
    }
    assert.deepEqual(calls, []);
});
test("mixed sync rejects legacy inputs before applying any receiver", async () => {
    const calls = [];
    setGPSTestHooksForTests({
        getGPSDevicePaths: async () => { calls.push("list"); return []; },
        createSerialConnection: (path) => { calls.push(path); throw new Error("unexpected serial access"); },
    });
    const body = JSON.stringify({ configs: [{ path: "COM4" }, { path: "simulation://old" }] });
    const req = new IncomingMessage(new Socket());
    req.method = "POST";
    req.url = "/config/sync";
    req.headers = { "content-type": "application/json", "content-length": String(body.length) };
    const res = new ServerResponse(req);
    const status = new Promise((resolve) => {
        res.end = () => { resolve(res.statusCode); return res; };
    });
    app(req, res);
    req.push(Buffer.from(body));
    req.push(null);
    assert.equal(await status, 400);
    assert.deepEqual(calls, []);
});
test("refresh requires a new position through the NMEA parser, not a cached fix or GSA", async () => {
    const directory = await mkdtemp(join(tmpdir(), "piphi-gps-peer-"));
    temporaryDirectories.push(directory);
    process.env.PIPHI_GPS_CONFIG_PATH = join(directory, "configs.json");
    process.env.GPS_FRESHNESS_INTERVAL_MS = "10";
    const peer = new SerialPeer();
    setGPSTestHooksForTests({ getGPSDevicePaths: async () => [], createSerialConnection: () => peer });
    const path = "/dev/ttyUSB0";
    await configureGPSDevice({ path, device_id: "synthetic-receiver" });
    const pending = refreshGPSDevice({ path });
    const sentence = buildRmcSentence(createUtcDateWithOffset(-2));
    peer.write(sentence.slice(0, 15));
    peer.write(`${sentence.slice(15)}\r\n`);
    assert.equal((await pending).success, true);
    const state = getRuntimeSnapshot();
    assert.equal(state.devices["synthetic-receiver"]?.connected, true);
    assert.equal(state.devices["synthetic-receiver"]?.fix_details.signal_state, "fixed");
    const gps = await getGPSerialPort(path);
    assert.ok(gps?.fixState.lastGoodFix);
    assert.equal(gps.fixState.lastGoodFix.metrics.speed_knots, 22.4);
    const cached = refreshGPSDevice({ path });
    peer.write(`${sentence}\r\n${buildGsaSentence()}\r\n`);
    peer.write(`${buildRmcSentence(createUtcDateWithOffset(), "V")}\r\n`);
    assert.equal((await cached).success, false);
    const staleState = getRuntimeSnapshot();
    assert.equal(staleState.devices["synthetic-receiver"]?.fix_details.signal_state, "stale");
    assert.equal(staleState.devices["synthetic-receiver"]?.fix_details.stale, true);
});
async function configuredPeer() {
    const directory = await mkdtemp(join(tmpdir(), "piphi-gps-freshness-"));
    temporaryDirectories.push(directory);
    process.env.PIPHI_GPS_CONFIG_PATH = join(directory, "configs.json");
    process.env.GPS_RECONNECT_BASE_MS = "30000";
    process.env.GPS_FRESHNESS_INTERVAL_MS = "50";
    const peer = new SerialPeer();
    setGPSTestHooksForTests({ getGPSDevicePaths: async () => [], createSerialConnection: () => peer });
    const path = "COM5";
    await configureGPSDevice({ path, device_id: "receiver" });
    const gps = await getGPSerialPort(path);
    assert.ok(gps);
    const latest = createUtcDateWithOffset(-2);
    peer.write(`${buildRmcSentence(latest)}\r\n`);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(getHealthSummary().devicesWithCurrentFix, 1);
    return { peer, gps, latest };
}
for (const offset of [-6, 60]) {
    test(`position offset ${offset}s and replay cannot satisfy refresh or move the last fix`, async () => {
        const { peer, gps, latest } = await configuredPeer();
        const pending = refreshGPSDevice();
        peer.write(`${buildRmcSentence(createUtcDateWithOffset(offset))}\r\n`);
        const afterBadPosition = gps.fixState.lastGoodFix?.tsMs;
        peer.write(`${buildRmcSentence(latest)}\r\n`);
        peer.isOpen = false;
        peer.emit("close");
        assert.equal((await pending).success, false);
        assert.equal(afterBadPosition, latest.getTime());
    });
}
test("monitor detects loss even when the serial close event is delayed", async () => {
    const { peer } = await configuredPeer();
    peer.isOpen = false;
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(getHealthSummary().connectedDevices, 0);
    assert.equal(getHealthSummary().devicesWithCurrentFix, 0);
});
test("close immediately clears live health and the monitor cannot resurrect it", async () => {
    const { peer, gps } = await configuredPeer();
    peer.isOpen = false;
    peer.emit("close");
    const immediate = getHealthSummary();
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(getHealthSummary().devicesWithCurrentFix, 0);
    assert.equal(immediate.connectedDevices, 0);
    assert.equal(immediate.devicesWithCurrentFix, 0);
    const state = getRuntimeSnapshot();
    assert.equal(state.devices.receiver.fix_details.signal_state, "unavailable");
    await gps.openSerialPort();
    assert.equal(getHealthSummary().devicesWithCurrentFix, 0);
    const pending = refreshGPSDevice();
    peer.write(`${buildRmcSentence(createUtcDateWithOffset())}\r\n`);
    assert.equal((await pending).success, true);
});
test("persisted configuration excludes secrets and restores after restart", async () => {
    const directory = await mkdtemp(join(tmpdir(), "piphi-gps-persistence-"));
    temporaryDirectories.push(directory);
    const path = join(directory, "configs.json");
    process.env.PIPHI_GPS_CONFIG_PATH = path;
    setGPSTestHooksForTests({ getGPSDevicePaths: async () => [], createSerialConnection: () => new SerialPeer() });
    await writeFile(path, `${JSON.stringify([
        {
            configId: "persisted-config",
            deviceId: "persisted-receiver",
            receiverId: "persisted-identity",
            integrationId: "official-usb-gps-integration",
            path: "/dev/ttyUSB3",
            containerId: "container-persisted",
            configName: "Persisted GPS",
        },
    ])}\n`);
    await restoreRuntimeConfigs();
    assert.equal(getActiveConfigs()[0]?.deviceId, "persisted-receiver");
    const persisted = await loadPersistedConfigs();
    assert.equal(persisted[0]?.path, "/dev/ttyUSB3");
    assert.equal((await readFile(path, "utf8")).includes("secret"), false);
    const target = { config_id: "persisted-config", path: "/dev/ttyUSB3" };
    await assert.rejects(deconfigureGPSDevice({ ...target, receiver_id: "persisted-receiver" }));
    assert.equal((await deconfigureGPSDevice({ ...target, receiverId: "persisted-identity" })).removed, 1);
});
test("stable receiver identity survives serial path changes", () => {
    const first = scoreGPSPort({
        path: "/dev/ttyUSB0",
        vendorId: "1546",
        productId: "01a7",
        serialNumber: "receiver-serial",
    });
    const second = scoreGPSPort({
        path: "/dev/ttyUSB7",
        vendorId: "1546",
        productId: "01a7",
        serialNumber: "receiver-serial",
    });
    assert.equal(first.id, second.id);
    assert.match(first.id, /^gps-[a-f0-9]{20}$/);
});
test("startup rehydrates managed runtime configuration from Core", async (t) => {
    const directory = await mkdtemp(join(tmpdir(), "piphi-gps-core-"));
    temporaryDirectories.push(directory);
    process.env.PIPHI_GPS_CONFIG_PATH = join(directory, "configs.json");
    setGPSTestHooksForTests({ getGPSDevicePaths: async () => [], createSerialConnection: () => new SerialPeer() });
    process.env.PIPHI_CONTAINER_ID = "core-container";
    process.env.PIPHI_INTEGRATION_ID = "191737e7-2f52-402e-a6e5-457a0cde256e";
    process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN = "core-token";
    let receivedToken = "";
    t.mock.method(globalThis, "fetch", async (_url, options) => {
        receivedToken = new Headers(options.headers).get("x-piphi-integration-token") ?? "";
        return Response.json([{
                active: true,
                config_id: "e3ef9fc4-3648-438e-aac4-d06965cec185",
                container_id: "core-container",
                integration_id: process.env.PIPHI_INTEGRATION_ID,
                config_data: {
                    id: "discovery-id",
                    device_id: "core-receiver",
                    path: "/dev/ttyUSB4",
                    container_id: "core-container",
                },
            }]);
    });
    process.env.PIPHI_CORE_BASE_URL = "https://core.invalid";
    await restoreRuntimeConfigs();
    assert.equal(receivedToken, "core-token");
    assert.equal(getActiveConfigs()[0]?.deviceId, "core-receiver");
    assert.equal(getActiveConfigs()[0]?.configId, "e3ef9fc4-3648-438e-aac4-d06965cec185");
});
