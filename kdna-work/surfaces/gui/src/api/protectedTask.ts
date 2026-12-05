import type {
  LibraryAssetEntry,
  ProtectedReadResult,
  ProtectedSlot,
  TaskActionResult,
  TaskJudgmentDetail,
  TaskJudgmentSelection,
} from "../api";

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  (globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  (globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

function authedFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(input, { ...init, headers });
}

export type ProtectedUnlockMethod = "device_key" | "recovery_code" | "password";
export type ProtectedAuthorizationScope = "desktop_task" | "session_turn";

/** Ephemeral single-task authorization payload sent with a protected task request.
 *  Transient credentials (`recovery_code` / `password`) stay strictly in memory and
 *  are never persisted to disk, tasks.json, or browser storage. */
export interface ProtectedTaskAuthorizationRequest {
  authorized: true;
  disclosure_acknowledged: true;
  asset_id: string;
  asset_version: string;
  asset_sha256: string;
  selected_judgment_ids: string[];
  target_provider: string;
  target_model: string;
  unlock_method: ProtectedUnlockMethod;
  recovery_code?: string;
  password?: string;
  slot_index?: number;
}

/** Sanitized cryptographic audit receipt persisted in tasks.json and exposed on TaskDetail. */
export interface ProtectedTaskAuthorizationReceipt {
  authorization_receipt_id: string;
  authorized: boolean;
  disclosure_acknowledged: boolean;
  authorized_at: string;
  protected_asset_sha256: string;
  selected_judgment_ids: string[];
  target_provider: string;
  target_model: string;
  unlock_method: ProtectedUnlockMethod | string;
  plaintext_persisted: false;
}

export interface TaskJudgmentDetailWithProtection extends TaskJudgmentDetail {
  protected?: boolean;
  protected_authorization?: ProtectedTaskAuthorizationReceipt | null;
}

export interface ProtectedTaskPreviewResult {
  ok: boolean;
  code?: string;
  error?: string;
  asset?: {
    asset_id: string;
    asset_version: string;
    asset_sha256: string;
    title: string;
    label?: string | null;
    state: string;
    protected: boolean;
  };
  selected_judgment_ids?: string[];
  target_provider?: string;
  target_model?: string;
  unlock?: {
    device_key_available: boolean;
    has_recovery: boolean;
    recovery_slot_index?: number | null;
    slots: ProtectedSlot[];
  };
  disclosure?: {
    plaintext_persisted: false;
    scope: string;
    requires_explicit_acknowledgement: boolean;
  };
}

export interface ProtectedTaskVerifyResult {
  ok: boolean;
  verified?: boolean;
  code?: string;
  error?: string;
  detail?: Record<string, unknown>;
  protected_authorization?: ProtectedTaskAuthorizationReceipt;
  hashes?: {
    content_sha256: string;
    prepared_block_sha256: string;
    bytes: number;
    format?: string;
  };
  read?: {
    channel?: string | null;
    status?: string | null;
    snapshot_id?: string | null;
    body_judgment_ids?: string[];
  };
}

export interface MobileJudgmentAuthorization {
  permit_id: string;
  device_id: string;
  device_name?: string;
  text: string;
  workspace: string;
  expires_at: string;
  selection: TaskJudgmentSelection;
  target_provider: string;
  target_model: string;
}

const mobileAuthorizationRoute = "/v1/tasks/mobile-judgment-authorization";

const KNOWN_PROVIDER_PREFIXES = new Set([
  "openai",
  "anthropic",
  "gemini",
  "google",
  "ollama",
  "bedrock",
  "vertex",
  "deepseek",
  "kimi",
  "moonshot",
  "qwen",
  "openrouter",
  "azure",
  "groq",
  "mistral",
  "xai",
  "minimax",
  "zhipu",
]);

export function parseExplicitModelTarget(
  rawModel?: string | null,
  explicitProvider?: string | null,
): { target_provider: string; target_model: string } | null {
  const modelText = (rawModel || "").trim();
  const providerText = (explicitProvider || "").trim().toLowerCase();
  if (!modelText) return null;
  if (providerText) {
    const colon = modelText.indexOf(":");
    if (colon > 0) {
      const prefix = modelText.slice(0, colon).trim().toLowerCase();
      const rest = modelText.slice(colon + 1).trim();
      if (prefix === providerText) {
        return rest ? { target_provider: providerText, target_model: rest } : null;
      }
    }
    return { target_provider: providerText, target_model: modelText };
  }
  const colon = modelText.indexOf(":");
  if (colon > 0) {
    const prefix = modelText.slice(0, colon).trim().toLowerCase();
    const rest = modelText.slice(colon + 1).trim();
    if (KNOWN_PROVIDER_PREFIXES.has(prefix) && rest) {
      return { target_provider: prefix, target_model: rest };
    }
  }
  return null;
}

export function splitModelTarget(
  rawModel?: string | null,
  explicitProvider?: string | null,
  defaultProvider = "openai",
): { target_provider: string; target_model: string } {
  const modelText = (rawModel || "").trim();
  const providerText = (explicitProvider || "").trim().toLowerCase();
  if (!modelText) {
    return { target_provider: providerText, target_model: "" };
  }
  if (providerText) {
    const colon = modelText.indexOf(":");
    if (colon > 0 && modelText.slice(0, colon).trim().toLowerCase() === providerText) {
      return { target_provider: providerText, target_model: modelText.slice(colon + 1).trim() };
    }
    return { target_provider: providerText, target_model: modelText };
  }
  const colon = modelText.indexOf(":");
  if (colon > 0) {
    const prefix = modelText.slice(0, colon).trim().toLowerCase();
    const rest = modelText.slice(colon + 1).trim();
    if (KNOWN_PROVIDER_PREFIXES.has(prefix) && rest) {
      return { target_provider: prefix, target_model: rest };
    }
  }
  return { target_provider: defaultProvider.toLowerCase(), target_model: modelText };
}

export function isProtectedEntry(entry?: LibraryAssetEntry | null): boolean {
  return Boolean(entry && (entry.protected || entry.requires_decryption));
}

export function getProtectedAuthorizationReceipt(
  judgment?: TaskJudgmentDetail | null,
): ProtectedTaskAuthorizationReceipt | null {
  if (!judgment) return null;
  const candidate = (judgment as TaskJudgmentDetailWithProtection).protected_authorization;
  if (!candidate || typeof candidate !== "object") return null;
  if (
    typeof candidate.authorization_receipt_id !== "string" ||
    !candidate.authorization_receipt_id ||
    typeof candidate.protected_asset_sha256 !== "string" ||
    candidate.plaintext_persisted !== false
  ) {
    return null;
  }
  return candidate;
}

export function shortSha256(digest?: string | null): string {
  const raw = (digest || "").trim();
  if (!raw) return "";
  const hex = raw.startsWith("sha256:") ? raw.slice("sha256:".length) : raw;
  return hex.length > 16 ? `sha256:${hex.slice(0, 8)}…${hex.slice(-6)}` : raw;
}

export function isZhLocale(language?: string): boolean {
  return (language || "zh").toLowerCase().startsWith("zh");
}

const PROTECTED_ERROR_MESSAGES: Record<string, { zh: string; en: string }> = {
  KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED: {
    zh: "个人加密判断需要本次任务的显式授权后才能解锁。",
    en: "Explicit single-task authorization is required before unlocking this encrypted judgment.",
  },
  KDNA_TASK_PROTECTED_DISCLOSURE_REQUIRED: {
    zh: "请先勾选确认披露声明，再授权发送给指定模型。",
    en: "Acknowledge the disclosure notice before authorizing outbound model access.",
  },
  KDNA_TASK_PROTECTED_ASSET_MISMATCH: {
    zh: "授权摘要与当前加密判断资产不一致，请重新确认授权。",
    en: "Authorization digest does not match the selected encrypted asset. Please re-authorize.",
  },
  KDNA_TASK_PROTECTED_SELECTION_MISMATCH: {
    zh: "授权范围与当前勾选的判断条目不一致，请重新确认授权。",
    en: "Authorized judgment list does not match your current selection.",
  },
  KDNA_TASK_PROTECTED_TARGET_REQUIRED: {
    zh: "请先选择本次任务使用的具体模型，再授权个人加密判断。",
    en: "Configure an active target provider and model before authorizing an encrypted judgment.",
  },
  KDNA_TASK_PROTECTED_TARGET_MISMATCH: {
    zh: "目标模型已变化，原有单次任务授权已自动失效，请重新授权。",
    en: "The outbound provider or model changed. Single-task authorization was rejected; please re-authorize.",
  },
  KDNA_TASK_PROTECTED_SCOPE_INVALID: {
    zh: "加密判断授权作用域参数无效。",
    en: "Invalid authorization scope for protected judgment preflight.",
  },
  KDNA_TASK_PROTECTED_UNLOCK_FAILED: {
    zh: "无法解锁该加密判断：密钥缺失、钥匙串未解锁或恢复码/口令错误。",
    en: "Could not unlock this encrypted judgment. Check your Keychain device key, recovery code, or password.",
  },
  KDNA_TASK_PROTECTED_CREDENTIAL_REQUIRED: {
    zh: "需要输入恢复码或口令才能完成此次解锁。",
    en: "A recovery code or password is required for this unlock method.",
  },
  KDNA_PROTECTION_AUTHENTICATION_FAILED: {
    zh: "恢复码或口令不正确，无法打开这份个人加密判断。",
    en: "The recovery code or password could not open this encrypted judgment.",
  },
  KDNA_PROTECTION_KEY_MISSING: {
    zh: "本机钥匙串中未找到设备密钥，请改用恢复码解锁。",
    en: "No device key was found in Keychain; unlock with the recovery code instead.",
  },
  KDNA_PROTECTION_KEYCHAIN_FAILED: {
    zh: "无法读取本机钥匙串，请先解锁钥匙串或改用恢复码。",
    en: "Could not read from the device Keychain. Unlock Keychain or use the recovery code.",
  },
  KDNA_PROTECTION_ASSET_CHANGED: {
    zh: "加密判断文件已发生变化，本次解锁已中止。",
    en: "The encrypted judgment file changed before it could be opened.",
  },
};

export function protectedTaskErrorMessage(code: string | undefined, language?: string): string {
  const zh = isZhLocale(language);
  if (code && PROTECTED_ERROR_MESSAGES[code]) {
    return zh ? PROTECTED_ERROR_MESSAGES[code].zh : PROTECTED_ERROR_MESSAGES[code].en;
  }
  return zh
    ? "加密判断授权校验未通过，未发送任何明文给模型。"
    : "Encrypted judgment authorization failed. No plaintext was sent to any model.";
}

export function unlockMethodLabel(method: string | undefined, language?: string): string {
  const zh = isZhLocale(language);
  switch (method) {
    case "device_key":
      return zh ? "本机钥匙串设备密钥" : "Device Keychain key";
    case "recovery_code":
      return zh ? "恢复码（仅内存）" : "Recovery code (memory only)";
    case "password":
      return zh ? "口令（仅内存）" : "Password (memory only)";
    default:
      return method || (zh ? "未知方式" : "Unknown");
  }
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const res = await authedFetch(`${httpBase()}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({ ok: false, error: "invalid_response" }));
  return data as T;
}

export function authorizeMobileJudgment(params: {
  device_id: string;
  text: string;
  workspace?: string;
  selection: TaskJudgmentSelection;
  protected_authorization: ProtectedTaskAuthorizationRequest;
}): Promise<{ ok: boolean; authorization?: MobileJudgmentAuthorization; code?: string }> {
  return postJson(mobileAuthorizationRoute, params);
}

export async function getPendingMobileJudgmentAuthorizations(): Promise<MobileJudgmentAuthorization[]> {
  const response = await authedFetch(`${httpBase()}${mobileAuthorizationRoute}/pending`, { cache: "no-store" });
  if (!response.ok) throw new Error("mobile_judgment_authorizations_unavailable");
  const body = await response.json();
  if (body?.ok !== true || !Array.isArray(body.authorizations)) {
    throw new Error("mobile_judgment_authorizations_unavailable");
  }
  return body.authorizations;
}

export async function cancelMobileJudgmentAuthorization(permitId: string): Promise<boolean> {
  const response = await authedFetch(`${httpBase()}${mobileAuthorizationRoute}/${encodeURIComponent(permitId)}`, {
    method: "DELETE",
  });
  const body = await response.json();
  if (!response.ok || body?.ok !== true || typeof body.cancelled !== "boolean") {
    throw new Error("mobile_judgment_authorization_cancel_failed");
  }
  return body.cancelled;
}

export async function listProtectedPersonalAssets(): Promise<{
  ok: boolean;
  assets: LibraryAssetEntry[];
}> {
  const res = await authedFetch(`${httpBase()}/v1/library/assets?include_hidden=true`);
  if (!res.ok) return { ok: false, assets: [] };
  const body = await res.json().catch(() => ({ ok: false, assets: [] }));
  const rows = Array.isArray(body?.assets) ? (body.assets as LibraryAssetEntry[]) : [];
  return {
    ok: body?.ok === true,
    assets: rows.filter((entry) => isProtectedEntry(entry)),
  };
}

export async function readProtectedTaskCatalog(params: {
  asset_id: string;
  version: string;
  recovery_code?: string;
  password?: string;
  slot_index?: number;
}): Promise<ProtectedReadResult> {
  const payload: Record<string, unknown> = {
    asset_id: params.asset_id,
    version: params.version,
    mode: "catalog",
    budget: 1_000_000,
  };
  if (params.recovery_code) payload.recovery_code = params.recovery_code;
  if (params.password) payload.password = params.password;
  if (params.slot_index !== undefined) payload.slot_index = params.slot_index;
  return postJson<ProtectedReadResult>("/v1/library/protected-read", payload);
}

export async function previewProtectedTaskAuthorization(params: {
  selection: TaskJudgmentSelection;
  target_provider?: string;
  target_model?: string;
  scope?: ProtectedAuthorizationScope;
}): Promise<ProtectedTaskPreviewResult> {
  const body: Record<string, unknown> = { selection: params.selection };
  if (params.target_provider) body.target_provider = params.target_provider;
  if (params.target_model) body.target_model = params.target_model;
  if (params.scope) body.scope = params.scope;
  return postJson<ProtectedTaskPreviewResult>("/v1/tasks/protected-authorization/preview", body);
}

export async function verifyProtectedTaskAuthorization(params: {
  selection: TaskJudgmentSelection;
  protected_authorization: ProtectedTaskAuthorizationRequest;
  target_provider?: string;
  target_model?: string;
  scope?: ProtectedAuthorizationScope;
}): Promise<ProtectedTaskVerifyResult> {
  const body: Record<string, unknown> = {
    selection: params.selection,
    protected_authorization: params.protected_authorization,
  };
  if (params.target_provider) body.target_provider = params.target_provider;
  if (params.target_model) body.target_model = params.target_model;
  if (params.scope) body.scope = params.scope;
  return postJson<ProtectedTaskVerifyResult>("/v1/tasks/protected-authorization/verify", body);
}

export async function createProtectedAuthorizedTask(params: {
  text: string;
  selection: TaskJudgmentSelection;
  protected_authorization: ProtectedTaskAuthorizationRequest;
  workspace?: string;
}): Promise<TaskActionResult> {
  const body: Record<string, unknown> = {
    text: params.text,
    selection: params.selection,
    protected_authorization: params.protected_authorization,
  };
  if (params.workspace !== undefined) body.workspace = params.workspace;
  return postJson<TaskActionResult>("/v1/tasks", body);
}
