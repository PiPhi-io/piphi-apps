export interface Settings {
  sidecarUrl: string;
  sidecarToken: string;
  configPath: string;
  reconcileIntervalMs: number;
  telemetryEndpoint?: string;
  eventEndpoint?: string;
  coreBaseUrl?: string;
  coreContainerId: string;
  coreIntegrationId: string;
  coreToken: string;
  allowMutations: boolean;
}

export const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const tokenPattern = /^[A-Za-z0-9._~+/-]+=*$/;

export function loopbackOrigin(value: string): string {
  if (!/^http:\/\/(?:127\.0\.0\.1|\[::1\]):[1-9]\d{0,4}\/?$/.test(value)
    || !URL.canParse(value)) throw new Error("A literal loopback HTTP origin with port is required");
  return value.replace(/\/$/, "");
}

export function settingsFromEnv(env: NodeJS.ProcessEnv = process.env): Settings {
  if (!env.PIPHI_MATTER_SIDECAR_URL) throw new Error("PIPHI_MATTER_SIDECAR_URL is required");
  const sidecarToken = env.PIPHI_MATTER_SIDECAR_TOKEN;
  const coreToken = env.PIPHI_INTEGRATION_INTERNAL_TOKEN;
  if (!sidecarToken || !tokenPattern.test(sidecarToken) || sidecarToken === coreToken?.trim()) {
    throw new Error("A distinct PIPHI_MATTER_SIDECAR_TOKEN is required");
  }
  if (!coreToken || !tokenPattern.test(coreToken)) throw new Error("PIPHI_INTEGRATION_INTERNAL_TOKEN is required");
  const coreContainerId = env.PIPHI_CONTAINER_ID;
  const coreIntegrationId = env.PIPHI_INTEGRATION_ID;
  if (!coreContainerId || !uuid.test(coreContainerId) || !coreIntegrationId || !uuid.test(coreIntegrationId)) {
    throw new Error("Core container and integration UUIDs are required");
  }
  const sidecarUrl = loopbackOrigin(env.PIPHI_MATTER_SIDECAR_URL);
  const interval = Number(env.PIPHI_MATTER_RECONCILE_INTERVAL_MS ?? 5000);
  const baseUrl = env.PIPHI_CORE_BASE_URL ? loopbackOrigin(env.PIPHI_CORE_BASE_URL) : undefined;
  const eventEndpoint = env.PIPHI_EVENTS_ENDPOINT || (baseUrl && `${baseUrl}/api/v2/events/ingest`);
  let coreOrigin = baseUrl && new URL(baseUrl).origin;
  for (const endpoint of [env.PIPHI_TELEMETRY_ENDPOINT, eventEndpoint]) {
    if (!endpoint) continue;
    const url = URL.parse(endpoint);
    if (!url || url.protocol !== "http:" || !["127.0.0.1", "[::1]"].includes(url.hostname)
      || url.username || url.password || url.hash || url.search || url.origin === new URL(sidecarUrl).origin
      || (coreOrigin && url.origin !== coreOrigin)) throw new Error("Invalid Core delivery destination");
    coreOrigin = url.origin;
  }
  return {
    sidecarUrl,
    sidecarToken,
    configPath: env.PIPHI_MATTER_CONFIG_PATH ?? "/app/data/config.json",
    reconcileIntervalMs: Number.isFinite(interval) && interval >= 250 ? interval : 5000,
    allowMutations: ["1", "true", "yes", "on"].includes(String(env.PIPHI_MATTER_ALLOW_CONTROL ?? "").trim().toLowerCase()),
    ...(env.PIPHI_TELEMETRY_ENDPOINT ? { telemetryEndpoint: env.PIPHI_TELEMETRY_ENDPOINT } : {}),
    ...(eventEndpoint ? { eventEndpoint } : {}),
    ...(baseUrl ? { coreBaseUrl: baseUrl } : {}),
    coreContainerId, coreIntegrationId, coreToken,
  };
}
