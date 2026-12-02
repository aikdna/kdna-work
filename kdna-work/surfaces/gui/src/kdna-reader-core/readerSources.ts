// Dual ReadSource convergence layer for Work's embedded KDNA Reader.
//
// Two strictly separated transport backends feed the exact same ReadSession and
// current-view-model.mjs projection kernel:
//   1. BrowserWorkerReadSource — local double-click/drop bytes, Tauri selectionId,
//      external password-protected .kdna (pure-JS RFC-0018 AEAD in-memory unlock),
//      public installed library assets (GET /v1/library/assets/{id}/{ver}/raw-bytes),
//      and built-in whitepapers. Runs in a dedicated module Web Worker (with
//      in-process fallback when Worker is unavailable in test/headless hosts).
//   2. WorkKeychainSidecarReadSource — exclusively for Work personal encrypted
//      Keychain vault assets via POST /v1/library/protected-read supporting
//      catalog / whole_asset / exact_selection / expand. Keychain device keys
//      never leave the Python/Node sidecar or enter the webview.

import { assetView, expansionView, judgmentView, wholeView } from "./current-view-model.mjs";
import { PUBLIC_READ_POLICY, createPublicReadSource, readOutcome } from "./read-source.mjs";
import { startPublicReadWorker } from "./read-worker-client.mjs";
import { createUnlockAdapter, inspectUnlock } from "./unlock-source.mjs";
import type {
  AssetFileMetadata,
  AssetView,
  BrowserWorkerOpenTarget,
  ExpansionBodyView,
  ExpansionHandle,
  ExpansionResultData,
  ExportOriginalResult,
  JudgmentView,
  OpenReadResult,
  ReadEnvelope,
  ReadOperationOptions,
  ReadOutcome,
  ReaderSource,
  SpecimenProfile,
  SpecimenProfileRequest,
  UnlockInspection,
  UnlockedReadMaterial,
  WholeView,
  WorkKeychainOpenTarget,
} from "./types";

export const WORK_KEYCHAIN_MAX_BUDGET = 1_000_000;
export const WORK_KEYCHAIN_POLICY = Object.freeze({
  budgetBytes: WORK_KEYCHAIN_MAX_BUDGET,
  maxBudgetBytes: WORK_KEYCHAIN_MAX_BUDGET,
  permissionMs: PUBLIC_READ_POLICY.permissionMs,
});

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

interface SidecarGlobals {
  __COWORKER_HTTP__?: string;
  __COWORKER_API_TOKEN__?: string;
}

function resolveHttpBase(explicitBase?: string): string {
  if (typeof explicitBase === "string" && explicitBase.trim()) {
    return explicitBase.replace(/\/+$/, "");
  }
  const runtimeBase = (globalThis as SidecarGlobals).__COWORKER_HTTP__;
  if (typeof runtimeBase === "string" && runtimeBase.trim()) {
    return runtimeBase.replace(/\/+$/, "");
  }
  return "http://127.0.0.1:8765";
}

function resolveAuthToken(explicit?: string | (() => string)): string {
  if (typeof explicit === "function") return explicit() || "";
  if (typeof explicit === "string") return explicit;
  const runtimeToken = (globalThis as SidecarGlobals).__COWORKER_API_TOKEN__;
  return typeof runtimeToken === "string" ? runtimeToken : "";
}

function buildAuthHeaders(
  authToken: string,
  extra?: Record<string, string>,
): Record<string, string> {
  const headers: Record<string, string> = { ...(extra || {}) };
  if (authToken) headers["X-Kdna-Work-Token"] = authToken;
  return headers;
}

function rowsOf<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

function termOf(value: unknown): string | undefined {
  if (typeof value === "string") return value;
  if (value && typeof value === "object" && typeof (value as { term?: unknown }).term === "string") {
    return (value as { term: string }).term;
  }
  return undefined;
}

function declaredItemCount(entries: unknown): number {
  if (!entries || typeof entries !== "object") return 0;
  const record = entries as { state?: unknown; value?: unknown };
  if (record.state !== "provided") return 0;
  return rowsOf<unknown>(record.value).filter((item) => Boolean(item && typeof item === "object")).length;
}

/**
 * Shared specimen-profile extraction logic matching public-read-worker.mjs so
 * Worker, in-process fallback, and Keychain Sidecar all produce identical 3D
 * double-helix hydration records.
 */
export function extractSpecimenProfile(
  judgmentId: string,
  body: ExpansionBodyView | null | undefined,
): SpecimenProfile | null {
  if (!body || body.kind !== "public-current-expansion") return null;
  if (body.target?.kind !== "judgment" || body.target.id !== judgmentId) return null;
  const value = body.assetEntry?.data as Record<string, unknown> | undefined;
  const nodes = body.data?.nodes as Array<Record<string, unknown>> | undefined;
  const tuple = body.data?.tuple as Record<string, string> | undefined;
  const methodObj = value?.method as Record<string, unknown> | undefined;
  const formTerm = termOf(value?.form);
  const answerTerm = termOf(value?.answer_kind);
  const methodTerm = termOf(methodObj?.method);
  if (
    !value ||
    value.id !== judgmentId ||
    !formTerm ||
    !answerTerm ||
    !methodTerm ||
    !Array.isArray(nodes) ||
    (tuple && (tuple.container !== "0.6.0" && tuple.container !== "0.5.0")) ||
    (tuple && tuple.payload_version !== "0.5.1")
  ) {
    return null;
  }
  const reasonIds = new Set(
    rowsOf<string | { id?: string }>(value.reason_refs).map((ref) =>
      typeof ref === "string" ? ref : ref?.id,
    ),
  );
  const boundaries = value.boundaries as { state?: string } | undefined;
  const misuse = value.misuse as { state?: string } | undefined;
  const exceptions = value.exceptions as { state?: string } | undefined;
  const coreExpression = value.core_expression as { statement?: unknown } | undefined;
  const statement =
    typeof coreExpression?.statement === "string"
      ? coreExpression.statement
      : typeof value.statement === "string"
        ? value.statement
        : "";
  return {
    id: judgmentId,
    parentRef: (value.parent_ref as string | null | undefined) ?? undefined,
    statement,
    form: { term: formTerm },
    answer: { term: answerTerm },
    method: {
      term: methodTerm,
      componentCount: rowsOf(methodObj?.components).length,
    },
    boundaries: { state: boundaries?.state },
    misuse: { state: misuse?.state },
    exceptions: { state: exceptions?.state },
    specimenCounts: {
      boundaries: declaredItemCount(boundaries),
      misuses: declaredItemCount(misuse),
      reasons: nodes.filter((node) => {
        const nodeValue = node?.value as Record<string, unknown> | undefined;
        return (
          node?.role === "reason" &&
          (nodeValue?.judgment_ref === judgmentId ||
            (typeof nodeValue?.id === "string" && reasonIds.has(nodeValue.id)))
        );
      }).length,
    },
  };
}

export async function readSpecimenProfilesViaExpand(
  expandFn: (
    sessionId: string,
    expansionId: string,
    options?: ReadOperationOptions,
  ) => Promise<ReadOutcome<ExpansionResultData>>,
  sessionId: string,
  requests: SpecimenProfileRequest[],
  options: ReadOperationOptions = {},
): Promise<ReadOutcome<SpecimenProfile[]>> {
  const profiles: SpecimenProfile[] = [];
  for (const { judgmentId, expansionId } of requests) {
    if (options.signal?.aborted) return { status: "cancelled" };
    const expanded = await expandFn(sessionId, expansionId, options);
    if (expanded.status === "cancelled") return { status: "cancelled" };
    if (expanded.status !== "available") continue;
    const profile = extractSpecimenProfile(judgmentId, expanded.data.body);
    if (profile) profiles.push(profile);
  }
  return { status: "available", data: profiles };
}

/**
 * Pure in-memory RFC-0018 AEAD password unlock helper for external protected
 * .kdna containers. Zero persistence, zero logging of password or key material.
 */
export async function unlockExternalKdnaBytes({
  bytes,
  password,
  slotIndex = 0,
  capabilities = { argon2id: true },
}: {
  bytes: Uint8Array;
  password: string;
  slotIndex?: number;
  capabilities?: { argon2id: boolean };
}): Promise<
  | { status: "available"; material: UnlockedReadMaterial }
  | { status: "failed"; code: string; message: string }
> {
  if (!(bytes instanceof Uint8Array) || bytes.length === 0) {
    return { status: "failed", code: "KDNA_ENVELOPE_SHAPE_INVALID", message: "Empty or invalid container bytes." };
  }
  if (typeof password !== "string" || password.length === 0) {
    return { status: "failed", code: "READER_PASSWORD_REQUIRED", message: "Password is required." };
  }
  const adapter = createUnlockAdapter({ capabilities });
  try {
    const result = await adapter.unlockAsset({
      envelopeBytes: bytes,
      password,
      slotIndex,
    });
    return {
      status: "available",
      material: {
        containerBytes: Uint8Array.from(bytes),
        plaintextEntryBytes: result.plaintext,
        observation: result.observation,
      },
    };
  } catch (err) {
    const code =
      err && typeof err === "object" && typeof (err as { code?: unknown }).code === "string"
        ? (err as { code: string }).code
        : "READER_UNLOCK_FAILED";
    const message = err instanceof Error ? err.message : "Unlock failed.";
    return { status: "failed", code, message };
  }
}

export function inspectExternalKdnaUnlock(bytes: Uint8Array): UnlockInspection | null {
  if (!(bytes instanceof Uint8Array) || bytes.length === 0) return null;
  try {
    return inspectUnlock(bytes);
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// 1. BrowserWorkerReadSource
// ---------------------------------------------------------------------------

export interface BrowserWorkerReadSourceOptions {
  httpBase?: string;
  authToken?: string | (() => string);
  fetchImpl?: FetchLike;
  readClaimedBytes?: (
    selectionId: string,
    options?: { signal?: AbortSignal },
  ) => Promise<{ name: string; bytes: Uint8Array }>;
  policy?: Partial<Record<keyof typeof PUBLIC_READ_POLICY, number>>;
  now?: () => number;
  useWorker?: boolean;
  workerFactory?: () => Worker;
  protectedSdk?: Record<string, unknown> | null;
  innerSource?: ReaderSource<{ name: string; bytes: Uint8Array }>;
}

async function resolveTargetBytes(
  target: BrowserWorkerOpenTarget,
  options: {
    httpBase?: string;
    authToken?: string | (() => string);
    fetchImpl: FetchLike;
    readClaimedBytes?: BrowserWorkerReadSourceOptions["readClaimedBytes"];
    signal?: AbortSignal;
  },
): Promise<ReadOutcome<{ name: string; bytes: Uint8Array }>> {
  if (!target || typeof target !== "object") {
    return {
      status: "failed",
      error: { code: "reader.file-size-or-type", message: "Invalid reader target." },
    };
  }
  if ("bytes" in target && target.bytes instanceof Uint8Array) {
    return {
      status: "available",
      data: {
        name: typeof target.name === "string" && target.name ? target.name : "selected.kdna",
        bytes: target.bytes,
      },
    };
  }
  if (target.kind === "selection") {
    if (typeof options.readClaimedBytes !== "function") {
      return {
        status: "unavailable",
        error: { code: "reader.native-identity-required", message: "Native selection reader unavailable." },
      };
    }
    try {
      const claimed = await options.readClaimedBytes(target.selectionId, { signal: options.signal });
      if (options.signal?.aborted) return { status: "cancelled" };
      if (!(claimed?.bytes instanceof Uint8Array) || claimed.bytes.length === 0) {
        return { status: "failed", error: { code: "reader.file-size-or-type" } };
      }
      return {
        status: "available",
        data: {
          name: target.name || claimed.name || "selected.kdna",
          bytes: claimed.bytes,
        },
      };
    } catch {
      return options.signal?.aborted
        ? { status: "cancelled" }
        : { status: "failed", error: { code: "reader.native-operation-failed" } };
    }
  }
  if (target.kind === "library-public") {
    const base = resolveHttpBase(options.httpBase);
    const url = `${base}/v1/library/assets/${encodeURIComponent(target.assetId)}/${encodeURIComponent(target.version)}/raw-bytes`;
    const headers = buildAuthHeaders(resolveAuthToken(options.authToken));
    let response: Response;
    try {
      response = await options.fetchImpl(url, {
        method: "GET",
        headers,
        cache: "no-store",
        redirect: "error",
        signal: options.signal,
      });
    } catch {
      return options.signal?.aborted
        ? { status: "cancelled" }
        : { status: "failed", error: { code: "READ_TRANSPORT_FAILURE" } };
    }
    if (options.signal?.aborted) return { status: "cancelled" };
    if (!response.ok) {
      let body: { code?: string; error?: string } | null = null;
      try {
        body = (await response.json()) as { code?: string; error?: string };
      } catch {
        body = null;
      }
      const code =
        typeof body?.code === "string" && body.code
          ? body.code
          : response.status === 403
            ? "READ_HOST_DENIED"
            : response.status === 404
              ? "reader.file-not-found"
              : "READ_TRANSPORT_FAILURE";
      return {
        status: response.status === 403 ? "denied" : "failed",
        error: {
          code,
          message: typeof body?.error === "string" ? body.error : undefined,
        },
      };
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    return {
      status: "available",
      data: {
        name: target.name || `${target.assetId}-${target.version}.kdna`,
        bytes,
      },
    };
  }
  if (target.kind === "url") {
    let response: Response;
    try {
      response = await options.fetchImpl(target.url, {
        method: "GET",
        cache: "no-store",
        signal: options.signal,
      });
    } catch {
      return options.signal?.aborted
        ? { status: "cancelled" }
        : { status: "failed", error: { code: "READ_TRANSPORT_FAILURE" } };
    }
    if (options.signal?.aborted) return { status: "cancelled" };
    if (!response.ok) {
      return { status: "failed", error: { code: "READ_TRANSPORT_FAILURE" } };
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    return {
      status: "available",
      data: {
        name: target.name || "asset.kdna",
        bytes,
      },
    };
  }
  return {
    status: "failed",
    error: { code: "reader.file-size-or-type", message: "Unsupported target type." },
  };
}

export function createBrowserWorkerReadSource(
  options: BrowserWorkerReadSourceOptions = {},
): ReaderSource<BrowserWorkerOpenTarget> {
  const fetchImpl: FetchLike = options.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
  const effectivePolicy = Object.freeze({ ...PUBLIC_READ_POLICY, ...(options.policy || {}) });
  let disposed = false;
  let innerPromise: Promise<ReaderSource<{ name: string; bytes: Uint8Array }>> | null = null;
  let runningOffMainThread = false;

  async function ensureInner(): Promise<ReaderSource<{ name: string; bytes: Uint8Array }>> {
    if (options.innerSource) return options.innerSource;
    if (!innerPromise) {
      innerPromise = (async () => {
        const canUseWorker =
          options.useWorker !== false &&
          (typeof options.workerFactory === "function" || typeof Worker === "function");
        if (canUseWorker) {
          try {
            const factory =
              options.workerFactory ??
              (() =>
                new Worker(new URL("./public-read-worker.mjs", import.meta.url), {
                  type: "module",
                  name: "KDNA Public Read",
                }));
            const workerSource = (await startPublicReadWorker(
              factory,
            )) as unknown as ReaderSource<{ name: string; bytes: Uint8Array }>;
            runningOffMainThread = true;
            return workerSource;
          } catch {
            // Fall back cleanly to in-process public-read source if Worker boot fails.
          }
        }
        runningOffMainThread = false;
        const local = createPublicReadSource({
          policy: options.policy,
          now: options.now,
          protectedSdk: options.protectedSdk ?? null,
        }) as unknown as ReaderSource<{ name: string; bytes: Uint8Array }>;
        return Object.freeze({
          ...local,
          readSpecimenProfiles: (
            sessionId: string,
            requests: SpecimenProfileRequest[],
            reqOptions?: ReadOperationOptions,
          ) => readSpecimenProfilesViaExpand(local.expand.bind(local), sessionId, requests, reqOptions),
        });
      })();
    }
    return innerPromise;
  }

  const source: ReaderSource<BrowserWorkerOpenTarget> = {
    kind: "browser-worker-read",
    policy: effectivePolicy,
    get offMainThread(): boolean {
      return runningOffMainThread;
    },
    async open(
      target: BrowserWorkerOpenTarget,
      context: ReadOperationOptions = {},
    ): Promise<ReadOutcome<OpenReadResult>> {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      if (context.signal?.aborted) return { status: "cancelled" };
      const resolved = await resolveTargetBytes(target, {
        httpBase: options.httpBase,
        authToken: options.authToken,
        fetchImpl,
        readClaimedBytes: options.readClaimedBytes,
        signal: context.signal,
      });
      if (resolved.status !== "available") return resolved;
      const file = resolved.data;
      if (file.bytes.length === 0 || file.bytes.length > effectivePolicy.fileBytes) {
        return { status: "failed", error: { code: "reader.file-size-or-type" } };
      }
      const inner = await ensureInner();
      if (disposed || context.signal?.aborted) return { status: "cancelled" };
      const result = await inner.open(file, {
        ...context,
        permission: context.permission ?? "explicit-file-selection",
      });
      if (result.status === "available") {
        return {
          status: "available",
          data: {
            ...result.data,
            asset: {
              ...result.data.asset,
              protectionSource: result.data.asset.protected ? "browser-worker" : undefined,
            },
          },
        };
      }
      if (result.status === "cancelled" || result.status === "denied") return result;
      // Honest RFC-0018 protected-container classification: when the public read chain
      // rejects an encrypted .kdna container, inspect slots without touching a password
      // and surface PROTECTION_BINDING_UNIMPLEMENTED + container bytes so ReadSession
      // transitions cleanly into `status: "locked"`.
      const inspection = inspectExternalKdnaUnlock(file.bytes);
      if (inspection && inspection.slots.length > 0) {
        return {
          status: "failed",
          error: {
            code: "PROTECTION_BINDING_UNIMPLEMENTED",
            message: "这份作品受许可保护，需要解锁后才能阅读。",
            bytes: Uint8Array.from(file.bytes),
            slots: inspection.slots,
          },
        };
      }
      return result;
    },
    async openUnlocked(
      target: BrowserWorkerOpenTarget,
      material: UnlockedReadMaterial,
      context: ReadOperationOptions = {},
    ): Promise<ReadOutcome<OpenReadResult>> {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      if (context.signal?.aborted) return { status: "cancelled" };
      if (
        !material ||
        !(material.containerBytes instanceof Uint8Array) ||
        !(material.plaintextEntryBytes instanceof Uint8Array) ||
        !material.observation
      ) {
        return { status: "failed", error: { code: "READER_PROTECTED_MATERIAL_INVALID" } };
      }
      const inner = await ensureInner();
      if (typeof inner.openUnlocked !== "function") {
        return { status: "unavailable", error: { code: "READER_PROTECTED_READ_UNAVAILABLE" } };
      }
      const name =
        (target && "name" in target && typeof target.name === "string" && target.name) ||
        "protected.kdna";
      const file = { name, bytes: material.containerBytes };
      const result = await inner.openUnlocked(file, material, {
        ...context,
        permission: context.permission ?? "explicit-file-selection",
      });
      if (result.status !== "available") return result;
      return {
        status: "available",
        data: {
          ...result.data,
          asset: {
            ...result.data.asset,
            protected: true,
            protectionSource: "browser-worker",
          },
        },
      };
    },
    async catalog(sessionId, reqOptions = {}) {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      return (await ensureInner()).catalog(sessionId, reqOptions);
    },
    async select(sessionId, judgmentId, reqOptions = {}) {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      return (await ensureInner()).select(sessionId, judgmentId, reqOptions);
    },
    async readAsset(sessionId, reqOptions = {}) {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      return (await ensureInner()).readAsset(sessionId, reqOptions);
    },
    async readSpecimenProfiles(sessionId, requests, reqOptions = {}) {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      const inner = await ensureInner();
      if (typeof inner.readSpecimenProfiles === "function") {
        return inner.readSpecimenProfiles(sessionId, requests, reqOptions);
      }
      return readSpecimenProfilesViaExpand(inner.expand.bind(inner), sessionId, requests, reqOptions);
    },
    async expand(sessionId, expansionId, reqOptions = {}) {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      return (await ensureInner()).expand(sessionId, expansionId, reqOptions);
    },
    async exportOriginal(sessionId, reqOptions = {}) {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      return (await ensureInner()).exportOriginal(sessionId, reqOptions);
    },
    async close(sessionId) {
      if (!innerPromise && !options.innerSource) return { status: "available", data: null };
      return (await ensureInner()).close(sessionId);
    },
    async dispose() {
      disposed = true;
      if (innerPromise || options.innerSource) {
        try {
          await (await ensureInner()).dispose();
        } catch {
          // Best-effort cleanup on dispose.
        }
      }
      innerPromise = null;
      runningOffMainThread = false;
    },
  };

  return Object.freeze(source);
}

// ---------------------------------------------------------------------------
// 2. WorkKeychainSidecarReadSource
// ---------------------------------------------------------------------------

export interface WorkKeychainSidecarReadSourceOptions {
  httpBase?: string;
  authToken?: string | (() => string);
  fetchImpl?: FetchLike;
  budgetBytes?: number;
  permissionMs?: number;
  now?: () => number;
}

interface SidecarProtectedReadResponse {
  ok: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  status?: string;
  protected?: boolean;
  envelope?: ReadEnvelope;
  entry?: {
    asset_id?: string;
    version?: string;
    title?: string;
    file?: string;
    state?: string;
    visibility?: string;
    protected?: boolean;
  };
  digests?: Record<string, { observed?: string; declared?: string }>;
  slot_index?: number;
}

interface KeychainSessionRecord {
  id: string;
  assetId: string;
  assetVersion: string;
  file: AssetFileMetadata;
  wholeEnvelope: ReadEnvelope;
  asset: AssetView;
  handles: Map<string, ExpansionHandle>;
  judgments: Map<string, JudgmentView>;
  expiresAt: number;
  closed: boolean;
  // Transient per-session credentials ONLY when the caller explicitly unlocks
  // with a recovery code or password instead of Keychain device key. Cleared on close().
  credential: {
    recoveryCode?: string;
    password?: string;
    slotIndex?: number;
  } | null;
}

function clampSidecarBudget(value: number | undefined, defaultBudget: number): number {
  const candidate = typeof value === "number" && Number.isFinite(value) ? Math.floor(value) : defaultBudget;
  return Math.max(1, Math.min(WORK_KEYCHAIN_MAX_BUDGET, candidate));
}

function classifySidecarFailure(
  status: number,
  body: SidecarProtectedReadResponse | null,
): ReadOutcome<never> {
  const code =
    typeof body?.code === "string" && body.code
      ? body.code
      : status === 401 || status === 403
        ? "READ_HOST_DENIED"
        : "KDNA_PROTECTION_READ_FAILED";
  const denied =
    status === 401 ||
    status === 403 ||
    code.includes("DENIED") ||
    code === "KDNA_PROTECTION_KEY_MISSING" ||
    code === "KDNA_PROTECTION_AUTHENTICATION_FAILED";
  return {
    status: denied ? "denied" : "failed",
    error: {
      code,
      message: typeof body?.error === "string" ? body.error : undefined,
      stage: body?.stage,
      field: body?.field,
      channel: "work-keychain-sidecar",
    },
  };
}

export function createWorkKeychainSidecarReadSource(
  options: WorkKeychainSidecarReadSourceOptions = {},
): ReaderSource<WorkKeychainOpenTarget> {
  const fetchImpl: FetchLike = options.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
  const now = options.now ?? Date.now;
  const defaultBudget = clampSidecarBudget(options.budgetBytes, WORK_KEYCHAIN_MAX_BUDGET);
  const permissionMs =
    typeof options.permissionMs === "number" && options.permissionMs > 0
      ? options.permissionMs
      : WORK_KEYCHAIN_POLICY.permissionMs;
  const policy = Object.freeze({
    budgetBytes: defaultBudget,
    maxBudgetBytes: WORK_KEYCHAIN_MAX_BUDGET,
    permissionMs,
  });

  const sessions = new Map<string, KeychainSessionRecord>();
  let disposed = false;

  function retainHandles(session: KeychainSessionRecord, envelope: ReadEnvelope): void {
    for (const handle of rowsOf<ExpansionHandle>(envelope.content?.expansion_handles)) {
      if (handle && typeof handle.handle_id === "string" && handle.handle_id) {
        session.handles.set(handle.handle_id, handle);
      }
    }
  }

  function checkSession(
    sessionId: string,
    reqOptions: ReadOperationOptions = {},
  ): { session: KeychainSessionRecord } | { failure: ReadOutcome<never> } {
    if (reqOptions.signal?.aborted) return { failure: { status: "cancelled" } };
    const session = sessions.get(sessionId);
    if (!session || disposed || session.closed) {
      return { failure: { status: "unavailable", error: { code: "reader.session-closed" } } };
    }
    if (now() >= session.expiresAt) {
      return { failure: { status: "denied", error: { code: "reader.permission-unavailable" } } };
    }
    return { session };
  }

  async function postProtectedRead(
    payload: Record<string, unknown>,
    signal?: AbortSignal,
  ): Promise<ReadOutcome<{ envelope: ReadEnvelope; response: SidecarProtectedReadResponse }>> {
    if (signal?.aborted) return { status: "cancelled" };
    const url = `${resolveHttpBase(options.httpBase)}/v1/library/protected-read`;
    const headers = buildAuthHeaders(resolveAuthToken(options.authToken), {
      "Content-Type": "application/json",
    });
    let res: Response;
    try {
      res = await fetchImpl(url, {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
        cache: "no-store",
        redirect: "error",
        signal,
      });
    } catch {
      return signal?.aborted
        ? { status: "cancelled" }
        : { status: "failed", error: { code: "READ_TRANSPORT_FAILURE", channel: "work-keychain-sidecar" } };
    }
    if (signal?.aborted) return { status: "cancelled" };
    let body: SidecarProtectedReadResponse | null = null;
    try {
      body = (await res.json()) as SidecarProtectedReadResponse;
    } catch {
      body = null;
    }
    if (!res.ok || !body || body.ok !== true || !body.envelope || typeof body.envelope !== "object") {
      return classifySidecarFailure(res.status, body);
    }
    const outcome = readOutcome({ channel: "read_envelope", envelope: body.envelope }) as ReadOutcome<ReadEnvelope>;
    if (outcome.status !== "available") return outcome;
    return { status: "available", data: { envelope: outcome.data, response: body } };
  }

  function credentialPayload(cred: KeychainSessionRecord["credential"]): Record<string, unknown> {
    if (!cred) return {};
    const out: Record<string, unknown> = {};
    if (typeof cred.recoveryCode === "string" && cred.recoveryCode) {
      out.recovery_code = cred.recoveryCode;
    } else if (typeof cred.password === "string" && cred.password) {
      out.password = cred.password;
    }
    if (typeof cred.slotIndex === "number" && Number.isInteger(cred.slotIndex)) {
      out.slot_index = cred.slotIndex;
    }
    return out;
  }

  const source: ReaderSource<WorkKeychainOpenTarget> = {
    kind: "work-keychain-sidecar",
    policy,
    offMainThread: false,
    async open(
      target: WorkKeychainOpenTarget,
      context: ReadOperationOptions = {},
    ): Promise<ReadOutcome<OpenReadResult>> {
      if (disposed) return { status: "unavailable", error: { code: "reader.source-disposed" } };
      if (context.signal?.aborted) return { status: "cancelled" };
      const assetId = typeof target?.assetId === "string" ? target.assetId.trim() : "";
      if (!assetId) {
        return {
          status: "failed",
          error: { code: "KDNA_PROTECTION_ASSET_ID_INVALID", field: "asset_id" },
        };
      }
      const credential: KeychainSessionRecord["credential"] =
        target.recoveryCode || target.password || target.slotIndex !== undefined
          ? {
              recoveryCode: target.recoveryCode,
              password: target.password,
              slotIndex: target.slotIndex,
            }
          : null;
      const payload: Record<string, unknown> = {
        asset_id: assetId,
        mode: "whole_asset",
        budget: clampSidecarBudget(context.budgetBytes, defaultBudget),
        ...(target.version ? { version: target.version } : {}),
        ...credentialPayload(credential),
      };
      const res = await postProtectedRead(payload, context.signal);
      if (res.status !== "available") return res;
      if (disposed || context.signal?.aborted) return { status: "cancelled" };
      const { envelope, response } = res.data;
      const resolvedAssetId = envelope.asset?.asset_id || response.entry?.asset_id || assetId;
      const resolvedVersion =
        envelope.asset?.asset_version || response.entry?.version || target.version || "";
      const expiresAt = now() + permissionMs;
      const fileMeta: AssetFileMetadata = {
        name: target.name || response.entry?.file || `${resolvedAssetId}.kdna`,
        sha256: envelope.digests?.A?.observed,
      };
      const baseAsset = assetView(envelope, fileMeta, expiresAt) as AssetView;
      const asset: AssetView = {
        ...baseAsset,
        protected: true,
        protectionProfile: "kdna.envelope.aead",
        protectionSource: "work-keychain-sidecar",
      };
      const sessionId = `keychain-session:${crypto.randomUUID()}`;
      const record: KeychainSessionRecord = {
        id: sessionId,
        assetId: resolvedAssetId,
        assetVersion: resolvedVersion,
        file: fileMeta,
        wholeEnvelope: envelope,
        asset,
        handles: new Map(),
        judgments: new Map(),
        expiresAt,
        closed: false,
        credential,
      };
      retainHandles(record, envelope);
      sessions.set(sessionId, record);
      return { status: "available", data: { sessionId, asset } };
    },
    async catalog(sessionId, reqOptions = {}) {
      const checked = checkSession(sessionId, reqOptions);
      if ("failure" in checked) return checked.failure;
      const { session } = checked;
      const res = await postProtectedRead(
        {
          asset_id: session.assetId,
          ...(session.assetVersion ? { version: session.assetVersion } : {}),
          mode: "catalog",
          budget: clampSidecarBudget(reqOptions.budgetBytes, defaultBudget),
          ...credentialPayload(session.credential),
        },
        reqOptions.signal,
      );
      if (res.status !== "available") return res;
      if (session.closed || disposed || reqOptions.signal?.aborted) return { status: "cancelled" };
      return {
        status: "available",
        data: rowsOf<{ judgment_id: string; focus: string }>(res.data.envelope.content?.catalog).map(
          (item) => ({ id: item.judgment_id, question: item.focus }),
        ),
      };
    },
    async select(sessionId, judgmentId, reqOptions = {}) {
      const checked = checkSession(sessionId, reqOptions);
      if ("failure" in checked) return checked.failure;
      const { session } = checked;
      const cached = session.judgments.get(judgmentId);
      if (cached) return { status: "available", data: cached };
      const res = await postProtectedRead(
        {
          asset_id: session.assetId,
          ...(session.assetVersion ? { version: session.assetVersion } : {}),
          mode: "exact_selection",
          selection: {
            asset_id: session.assetId,
            asset_version: session.assetVersion,
            judgment_ids: [judgmentId],
          },
          budget: clampSidecarBudget(reqOptions.budgetBytes, defaultBudget),
          ...credentialPayload(session.credential),
        },
        reqOptions.signal,
      );
      if (res.status !== "available") return res;
      if (session.closed || disposed || reqOptions.signal?.aborted) return { status: "cancelled" };
      retainHandles(session, res.data.envelope);
      const view = judgmentView(res.data.envelope, session.asset) as JudgmentView;
      session.judgments.set(judgmentId, view);
      return { status: "available", data: view };
    },
    async readAsset(sessionId, reqOptions = {}) {
      const checked = checkSession(sessionId, reqOptions);
      if ("failure" in checked) return checked.failure;
      const { session } = checked;
      const view = wholeView(session.wholeEnvelope) as WholeView;
      return { status: "available", data: view };
    },
    async expand(sessionId, expansionId, reqOptions = {}) {
      const checked = checkSession(sessionId, reqOptions);
      if ("failure" in checked) return checked.failure;
      const { session } = checked;
      const handle = session.handles.get(expansionId);
      if (!handle) {
        return {
          status: "unavailable",
          error: { code: "reader.expansion-handle-unavailable" },
        };
      }
      const res = await postProtectedRead(
        {
          asset_id: session.assetId,
          ...(session.assetVersion ? { version: session.assetVersion } : {}),
          mode: "expand",
          handle,
          budget: clampSidecarBudget(reqOptions.budgetBytes, defaultBudget),
          ...credentialPayload(session.credential),
        },
        reqOptions.signal,
      );
      if (res.status !== "available") return res;
      if (session.closed || disposed || reqOptions.signal?.aborted) return { status: "cancelled" };
      retainHandles(session, res.data.envelope);
      const body = expansionView(res.data.envelope, session.asset, handle.target) as ExpansionBodyView;
      return {
        status: "available",
        data: {
          body,
          expansionContext: {
            handleId: handle.handle_id,
            anchor: handle.anchor,
            target: handle.target,
            snapshotId: res.data.envelope.snapshot_id,
          },
        },
      };
    },
    async readSpecimenProfiles(sessionId, requests, reqOptions = {}) {
      const checked = checkSession(sessionId, reqOptions);
      if ("failure" in checked) return checked.failure;
      return readSpecimenProfilesViaExpand(source.expand.bind(source), sessionId, requests, reqOptions);
    },
    async exportOriginal(sessionId, reqOptions = {}): Promise<ReadOutcome<ExportOriginalResult>> {
      const checked = checkSession(sessionId, reqOptions);
      if ("failure" in checked) return checked.failure;
      // Personal encrypted Keychain vault assets keep their raw file boundary on
      // the local host and never dump unauthenticated bytes through webview JS.
      return {
        status: "denied",
        error: {
          code: "work.keychain-export-via-vault-only",
          message: "个人加密金库原件请通过受保护导出流程另存。",
        },
      };
    },
    async close(sessionId) {
      const session = sessions.get(sessionId);
      if (session) {
        session.closed = true;
        session.credential = null;
        session.handles.clear();
        session.judgments.clear();
        sessions.delete(sessionId);
      }
      return { status: "available", data: null };
    },
    async dispose() {
      disposed = true;
      for (const id of [...sessions.keys()]) {
        await source.close(id);
      }
    },
  };

  return Object.freeze(source);
}

/**
 * Convenience class wrappers matching architectural naming in Wave C1/C2.
 */
export class BrowserWorkerReadSource implements ReaderSource<BrowserWorkerOpenTarget> {
  private readonly inner: ReaderSource<BrowserWorkerOpenTarget>;

  constructor(options: BrowserWorkerReadSourceOptions = {}) {
    this.inner = createBrowserWorkerReadSource(options);
  }

  get kind(): string {
    return this.inner.kind;
  }

  get policy(): Readonly<Record<string, number>> {
    return this.inner.policy;
  }

  get offMainThread(): boolean {
    return Boolean(this.inner.offMainThread);
  }

  open(target: BrowserWorkerOpenTarget, options?: ReadOperationOptions) {
    return this.inner.open(target, options);
  }

  openUnlocked(
    target: BrowserWorkerOpenTarget,
    material: UnlockedReadMaterial,
    options?: ReadOperationOptions,
  ) {
    return this.inner.openUnlocked!(target, material, options);
  }

  catalog(sessionId: string, options?: ReadOperationOptions) {
    return this.inner.catalog(sessionId, options);
  }

  select(sessionId: string, judgmentId: string, options?: ReadOperationOptions) {
    return this.inner.select(sessionId, judgmentId, options);
  }

  readAsset(sessionId: string, options?: ReadOperationOptions) {
    return this.inner.readAsset(sessionId, options);
  }

  readSpecimenProfiles(
    sessionId: string,
    requests: SpecimenProfileRequest[],
    options?: ReadOperationOptions,
  ) {
    return this.inner.readSpecimenProfiles!(sessionId, requests, options);
  }

  expand(sessionId: string, expansionId: string, options?: ReadOperationOptions) {
    return this.inner.expand(sessionId, expansionId, options);
  }

  exportOriginal(sessionId: string, options?: ReadOperationOptions) {
    return this.inner.exportOriginal(sessionId, options);
  }

  close(sessionId: string) {
    return this.inner.close(sessionId);
  }

  dispose() {
    return this.inner.dispose();
  }
}

export class WorkKeychainSidecarReadSource implements ReaderSource<WorkKeychainOpenTarget> {
  private readonly inner: ReaderSource<WorkKeychainOpenTarget>;

  constructor(options: WorkKeychainSidecarReadSourceOptions = {}) {
    this.inner = createWorkKeychainSidecarReadSource(options);
  }

  get kind(): string {
    return this.inner.kind;
  }

  get policy(): Readonly<Record<string, number>> {
    return this.inner.policy;
  }

  get offMainThread(): boolean {
    return false;
  }

  open(target: WorkKeychainOpenTarget, options?: ReadOperationOptions) {
    return this.inner.open(target, options);
  }

  catalog(sessionId: string, options?: ReadOperationOptions) {
    return this.inner.catalog(sessionId, options);
  }

  select(sessionId: string, judgmentId: string, options?: ReadOperationOptions) {
    return this.inner.select(sessionId, judgmentId, options);
  }

  readAsset(sessionId: string, options?: ReadOperationOptions) {
    return this.inner.readAsset(sessionId, options);
  }

  readSpecimenProfiles(
    sessionId: string,
    requests: SpecimenProfileRequest[],
    options?: ReadOperationOptions,
  ) {
    return this.inner.readSpecimenProfiles!(sessionId, requests, options);
  }

  expand(sessionId: string, expansionId: string, options?: ReadOperationOptions) {
    return this.inner.expand(sessionId, expansionId, options);
  }

  exportOriginal(sessionId: string, options?: ReadOperationOptions) {
    return this.inner.exportOriginal(sessionId, options);
  }

  close(sessionId: string) {
    return this.inner.close(sessionId);
  }

  dispose() {
    return this.inner.dispose();
  }
}
