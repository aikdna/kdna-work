// Desktop mobile pairing, relay invite code, identity fingerprint, and approval API client (Pillar E4).

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string) ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string) ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(input, { ...init, headers });
}

async function parseJsonSafe<T>(res: Response): Promise<T> {
  if (typeof res.text === "function") {
    const text = await res.text();
    if (!text) return {} as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      return {} as T;
    }
  }
  if (typeof res.json === "function") {
    try {
      const data = await res.json();
      return (data ?? {}) as T;
    } catch {
      return {} as T;
    }
  }
  return {} as T;
}

export interface PairedMobileDevice {
  device_id: string;
  display_name: string;
  platform: string;
  state: "active" | "revoked" | string;
  account_id?: string;
  public_key?: string;
  created_at?: string;
  last_seen_at?: string;
  revoked_at?: string;
  revoked_reason?: string;
}

export interface PendingPairingRequest {
  pairing_id: string;
  state: string;
  device_name: string;
  platform: string;
  origin?: "relay" | "local" | string;
  account_id?: string;
  public_key?: string;
  created_at?: string;
  submitted_at?: string;
  expires_at?: string;
  reason?: string;
}

export interface RelayTrustStatus {
  installed: boolean;
  key_id?: string;
  source?: string;
  installed_at?: string;
  key_count?: number;
}

export interface MobileRelayStatus {
  configured: boolean;
  relay_state: string;
  queued: number;
  last_error?: string;
  records?: number;
}

export interface DesktopEdgeRingPublic {
  suite?: string;
  identity_fingerprint: string;
  window_seconds?: number;
  primary?: string;
  epochs?: unknown[];
}

export interface DesktopEdgeStatus {
  edge_mode: "plain" | "sealed" | string;
  suite?: string;
  crypto_available?: boolean;
  window_seconds?: number;
  queue_ttl_seconds?: number;
  last_refusal?: string;
  ring?: DesktopEdgeRingPublic;
}

export interface MobileDevicesSnapshot {
  ok?: boolean;
  devices: PairedMobileDevice[];
  pending_pairings: PendingPairingRequest[];
  requires_verified_account?: boolean;
  relay_trust?: RelayTrustStatus;
  relay?: MobileRelayStatus;
  edge?: DesktopEdgeStatus;
  code?: string;
  error?: string;
}

export interface PairingCodeResponse {
  ok: boolean;
  pairing_id?: string;
  code?: string;
  expires_at?: string;
  expires_in?: number;
  pairing_qr_image?: string;
  pairing_uri?: string;
  pairing_bundle?: Record<string, unknown>;
  desktop_url?: string;
  desktop_tls_spki_sha256?: string;
  desktop_fingerprint?: string;
  account_id?: string;
  relay_url?: string;
  origin?: "relay" | "local";
  fallback_reason?: string;
  error_code?: string;
  error?: string;
}

export interface RelayConnectResponse {
  ok: boolean;
  connected?: boolean;
  trust?: Record<string, unknown>;
  code?: string;
  error?: string;
}

export interface PairingDecisionResponse {
  ok: boolean;
  pairing_id?: string;
  device?: PairedMobileDevice;
  cloud_notice?: Record<string, unknown> | null;
  identity_notice?: "sent" | "pending" | "unavailable";
  code?: string;
  error?: string;
}

export interface DeviceRevokeResponse {
  ok: boolean;
  device?: PairedMobileDevice;
  voided_deliveries?: number;
  code?: string;
  error?: string;
}

export async function getMobileDevicesSnapshot(): Promise<MobileDevicesSnapshot> {
  const res = await authedFetch(`${httpBase()}/v1/devices`);
  if (!res.ok) {
    throw new Error(`devices: HTTP ${res.status}`);
  }
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const devices = Array.isArray(data.devices) ? (data.devices as PairedMobileDevice[]) : [];
  const pendingPairings = Array.isArray(data.pending_pairings)
    ? (data.pending_pairings as PendingPairingRequest[])
    : [];
  return {
    ok: true,
    devices,
    pending_pairings: pendingPairings,
    requires_verified_account: typeof data.requires_verified_account === "boolean"
      ? data.requires_verified_account
      : undefined,
    relay_trust:
      data.relay_trust && typeof data.relay_trust === "object"
        ? (data.relay_trust as RelayTrustStatus)
        : undefined,
    relay:
      data.relay && typeof data.relay === "object"
        ? (data.relay as MobileRelayStatus)
        : undefined,
    edge:
      data.edge && typeof data.edge === "object"
        ? (data.edge as DesktopEdgeStatus)
        : undefined,
  };
}

function normalizePairingCodeResponse(
  raw: Record<string, unknown>,
  httpOk: boolean,
  status: number,
  origin: "relay" | "local",
): PairingCodeResponse {
  const rawCode = typeof raw.code === "string" ? raw.code.trim() : "";
  const qrImage = origin === "relay" && typeof raw.pairing_qr_image === "string"
    ? raw.pairing_qr_image
    : undefined;
  const pairingUri = typeof raw.pairing_uri === "string" && raw.pairing_uri.startsWith("kdna-pair://invite?p=")
    ? raw.pairing_uri
    : undefined;
  const desktopUrl = typeof raw.desktop_url === "string" && raw.desktop_url.startsWith("https://")
    ? raw.desktop_url
    : undefined;
  const desktopTlsPin = typeof raw.desktop_tls_spki_sha256 === "string" && raw.desktop_tls_spki_sha256.trim().length > 0
    ? raw.desktop_tls_spki_sha256.trim()
    : undefined;
  const desktopFp = typeof raw.desktop_fingerprint === "string" && raw.desktop_fingerprint.trim().length > 0
    ? raw.desktop_fingerprint.trim()
    : undefined;
  const pairingBundle = raw.pairing_bundle && typeof raw.pairing_bundle === "object" && !Array.isArray(raw.pairing_bundle)
    ? (raw.pairing_bundle as Record<string, unknown>)
    : undefined;
  const ok = httpOk && raw.ok !== false && (rawCode.length > 0 || (raw.ok === true && Boolean(qrImage)));
  return {
    ok,
    pairing_id: typeof raw.pairing_id === "string" ? raw.pairing_id : undefined,
    code: ok && typeof raw.code === "string" ? raw.code : undefined,
    expires_at: typeof raw.expires_at === "string" ? raw.expires_at : undefined,
    expires_in: typeof raw.expires_in === "number" ? raw.expires_in : undefined,
    pairing_qr_image: ok ? qrImage : undefined,
    pairing_uri: ok ? pairingUri : undefined,
    pairing_bundle: ok ? pairingBundle : undefined,
    desktop_url: ok ? desktopUrl : undefined,
    desktop_tls_spki_sha256: ok ? desktopTlsPin : undefined,
    desktop_fingerprint: ok ? desktopFp : undefined,
    account_id: typeof raw.account_id === "string" ? raw.account_id : undefined,
    relay_url: ok && origin === "relay" && typeof raw.relay_url === "string"
      ? raw.relay_url
      : undefined,
    origin,
    error_code:
      !ok && rawCode.length > 0
        ? raw.code as string
        : !ok && typeof raw.error_code === "string" && raw.error_code.trim().length > 0
          ? raw.error_code
          : undefined,
    error: typeof raw.error === "string" ? raw.error : !ok ? `HTTP ${status}` : undefined,
  };
}

export async function requestRelayPairingCode(): Promise<PairingCodeResponse> {
  const res = await authedFetch(`${httpBase()}/v1/devices/relay-pairing-code`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizePairingCodeResponse(data, res.ok, res.status, "relay");
}

export async function requestLocalPairingCode(): Promise<PairingCodeResponse> {
  const res = await authedFetch(`${httpBase()}/v1/devices/pairing-code`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizePairingCodeResponse(data, res.ok, res.status, "local");
}

export async function connectMobileRelay(): Promise<RelayConnectResponse> {
  const res = await authedFetch(`${httpBase()}/v1/devices/relay/connect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const trustObj =
    data.trust && typeof data.trust === "object"
      ? (data.trust as Record<string, unknown>)
      : undefined;
  const topCode = typeof data.code === "string" && data.code.trim() ? data.code.trim() : undefined;
  const trustCode =
    typeof trustObj?.code === "string" && trustObj.code.trim() ? trustObj.code.trim() : undefined;
  const code =
    topCode ?? trustCode ?? (!ok && trustObj && trustObj.ok === false ? "relay_trust_failed" : undefined);
  const topError =
    typeof data.error === "string" && data.error.trim() ? data.error.trim() : undefined;
  const trustError =
    typeof trustObj?.error === "string" && trustObj.error.trim() ? trustObj.error.trim() : undefined;
  return {
    ok,
    connected: typeof data.connected === "boolean" ? data.connected : ok,
    trust: trustObj,
    code,
    error: topError ?? trustError ?? (!ok && !res.ok ? `HTTP ${res.status}` : undefined),
  };
}

export async function decideMobilePairing(
  pairingId: string,
  opts: { approve: boolean; reason?: string },
): Promise<PairingDecisionResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/devices/pairing/${encodeURIComponent(pairingId)}/decide`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        approve: Boolean(opts.approve),
        reason: opts.reason ?? "",
      }),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    pairing_id: pairingId,
    device:
      data.device && typeof data.device === "object"
        ? (data.device as PairedMobileDevice)
        : undefined,
    cloud_notice:
      data.cloud_notice && typeof data.cloud_notice === "object"
        ? (data.cloud_notice as Record<string, unknown>)
        : null,
    identity_notice: data.identity_notice === "sent" || data.identity_notice === "pending" ||
      data.identity_notice === "unavailable" ? data.identity_notice : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function revokeMobileDevice(
  deviceId: string,
  reason?: string,
): Promise<DeviceRevokeResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/devices/${encodeURIComponent(deviceId)}/revoke`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: reason ?? "" }),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    device:
      data.device && typeof data.device === "object"
        ? (data.device as PairedMobileDevice)
        : undefined,
    voided_deliveries:
      typeof data.voided_deliveries === "number" ? data.voided_deliveries : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}
