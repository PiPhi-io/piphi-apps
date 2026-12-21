import { configureGPSDevice } from "./gps.js";
import { loadPersistedConfigs, persistConfigs } from "./persistence.js";
import { getActiveConfigs, requireHardwareMode, setRuntimeError, validSerialInput } from "./runtime.js";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
function isRecord(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
}
async function fetchCoreConfigs() {
    const baseUrl = String(process.env.PIPHI_CORE_BASE_URL ?? "").replace(/\/$/, "");
    const containerId = String(process.env.PIPHI_CONTAINER_ID ?? "").trim();
    const integrationId = process.env.PIPHI_INTEGRATION_ID?.trim();
    const token = String(process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN ?? "").trim();
    if (!baseUrl || !containerId || !token)
        return [];
    const url = new URL("/api/v2/integrations/config/fetch/all/by/container/internal", baseUrl);
    url.searchParams.set("container_id", containerId);
    const response = await fetch(url, {
        redirect: "error",
        headers: {
            "X-Container-Id": containerId,
            "X-PiPhi-Integration-Token": token,
        },
        signal: AbortSignal.timeout(5000),
    });
    if (!response.ok || !integrationId || !UUID.test(integrationId))
        return [];
    const rows = (await response.json());
    if (!Array.isArray(rows))
        return [];
    const configs = [];
    for (const row of rows) {
        if (!isRecord(row) || row.active !== true || row.container_id !== containerId ||
            row.integration_id !== integrationId || typeof row.config_id !== "string" ||
            !UUID.test(row.config_id))
            continue;
        const data = row.config_data;
        if (!validSerialInput(row) || !isRecord(data) || !validSerialInput(data, true))
            continue;
        if (("container_id" in data && data.container_id !== containerId) ||
            ("integration_id" in data && data.integration_id !== integrationId) ||
            ("config_id" in data && data.config_id !== row.config_id))
            continue;
        // Core's pull endpoint returns saved fields, including any draft discovery id.
        configs.push({
            ...data,
            id: row.config_id,
            config_id: row.config_id,
            container_id: containerId,
            integration_id: integrationId,
        });
    }
    return configs;
}
async function restoreReceiver(config) {
    try {
        // Never replace the source snapshot with a partially restored set.
        await configureGPSDevice(config, { persist: false });
    }
    catch {
        setRuntimeError(new Error("GPS receiver restore failed"));
    }
}
export async function restoreRuntimeConfigs() {
    requireHardwareMode();
    const env = process.env;
    if (env.PIPHI_RUNTIME_MODE?.trim().toLowerCase() === "managed" ||
        env.PIPHI_CONTAINER_ID || env.PIPHI_INTEGRATION_ID || env.PIPHI_INTEGRATION_INTERNAL_TOKEN) {
        try {
            const configs = await fetchCoreConfigs();
            for (const config of configs)
                await restoreReceiver(config);
            const active = getActiveConfigs();
            if (active.length)
                await persistConfigs(active);
        }
        catch {
            // Leave the runtime available for Core reconciliation. A snapshot cannot authorize serial access.
        }
        return;
    }
    const local = await loadPersistedConfigs();
    for (const config of local) {
        if (!validSerialInput(config, true))
            continue;
        await restoreReceiver({
            id: config.configId,
            config_id: config.configId,
            device_id: config.deviceId,
            ...(config.receiverId && { receiver_id: config.receiverId }),
            integration_id: config.integrationId,
            container_id: config.containerId,
            configName: config.configName,
            path: config.path,
        });
    }
}
