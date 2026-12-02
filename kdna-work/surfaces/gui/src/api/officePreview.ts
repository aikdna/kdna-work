// Lightweight Office (.docx / .pptx) preview API client.
// Kept modular in src/api/officePreview.ts without modifying src/api.ts.

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string) ||
  ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP) ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string) ||
  ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN) ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

const assistantContextHeader = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_ASSISTANT_CONTEXT__ as string) || "";

function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  const ctx = assistantContextHeader();
  if (ctx && !headers.has("X-Assistant-Context")) {
    headers.set("X-Assistant-Context", ctx);
  }
  return globalThis.fetch(input, { ...init, headers, cache: "no-store" });
}

export interface DocxHeadingBlock {
  type: "heading";
  level: number;
  text: string;
}

export interface DocxParagraphBlock {
  type: "paragraph";
  text: string;
}

export interface DocxListItemBlock {
  type: "list_item";
  level: number;
  ordered: boolean;
  text: string;
}

export interface DocxTableBlock {
  type: "table";
  rows: string[][];
}

export type DocxBlock =
  | DocxHeadingBlock
  | DocxParagraphBlock
  | DocxListItemBlock
  | DocxTableBlock;

export interface DocxPreviewStats {
  paragraphs: number;
  tables: number;
  characters: number;
}

export interface DocxPreviewData {
  ok: true;
  kind: "docx";
  filename: string;
  blocks: DocxBlock[];
  stats: DocxPreviewStats;
  truncated: boolean;
  historical?: boolean;
}

export interface PptxSlide {
  index: number;
  title: string;
  body_lines: string[];
  tables: string[][][];
  notes: string;
}

export interface PptxPreviewData {
  ok: true;
  kind: "pptx";
  filename: string;
  slides: PptxSlide[];
  slide_count: number;
  truncated: boolean;
  historical?: boolean;
}

export interface OfficePreviewErrorResponse {
  ok: false;
  code?: string;
  error: string;
  status?: number;
}

export type OfficePreviewResponse =
  | DocxPreviewData
  | PptxPreviewData
  | OfficePreviewErrorResponse;

export interface FetchOfficePreviewParams {
  path: string;
  sessionId?: string;
  history?: boolean;
  replyId?: string | null;
  signal?: AbortSignal;
}

/** True when a filename or path points to a `.docx` or `.pptx` supported by inline preview. */
export function isPreviewableOfficePath(nameOrPath: string): boolean {
  return /\.(docx|pptx)$/i.test((nameOrPath || "").trim());
}

/** Fetch structured `.docx` / `.pptx` preview data from `GET /v1/files/office-preview`. */
export async function fetchOfficePreview(
  params: FetchOfficePreviewParams,
): Promise<OfficePreviewResponse> {
  const query = new URLSearchParams();
  query.set("path", params.path);
  if (params.sessionId) query.set("session_id", params.sessionId);
  if (params.history) query.set("history", "true");
  if (params.replyId) query.set("reply_id", params.replyId);

  const url = `${httpBase()}/v1/files/office-preview?${query.toString()}`;
  try {
    const res = await authedFetch(url, { signal: params.signal });
    let data: unknown = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }

    if (
      res.ok &&
      data &&
      typeof data === "object" &&
      (data as Record<string, unknown>).ok === true &&
      ((data as Record<string, unknown>).kind === "docx" ||
        (data as Record<string, unknown>).kind === "pptx")
    ) {
      return data as DocxPreviewData | PptxPreviewData;
    }

    const obj = data && typeof data === "object" ? (data as Record<string, unknown>) : null;
    const code = typeof obj?.code === "string" ? obj.code : `http_${res.status}`;
    const error =
      typeof obj?.error === "string" && obj.error.trim()
        ? obj.error
        : `office_preview: HTTP ${res.status}`;
    return { ok: false, code, error, status: res.status };
  } catch (err) {
    if (params.signal?.aborted) {
      return { ok: false, code: "aborted", error: "aborted" };
    }
    return {
      ok: false,
      code: "network_error",
      error: err instanceof Error ? err.message : String(err),
    };
  }
}
