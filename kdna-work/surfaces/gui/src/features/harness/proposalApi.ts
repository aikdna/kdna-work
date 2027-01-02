import { getSidecarReadConnection } from "../../api";
import type { TurnCheckpointRewindPreview } from "../../api/turnCheckpoints";
import type { RestoreMode } from "../../api/turnChanges";

export interface KdnaProposalBaseAsset {
  asset_id: string;
  asset_version: string;
  artifact_digest: string;
}

export interface KdnaProposalOperation {
  op: "add" | "update" | "withdraw" | "remove";
  id?: string;
  judgment?: Record<string, unknown>;
  reason?: string;
}

export interface ExportKdnaProposalDirectRequest {
  out_dir: string;
  operations: KdnaProposalOperation[];
  asset_path?: string;
  base_asset?: KdnaProposalBaseAsset;
  rationale?: string;
  summary?: string;
  language?: string;
  source_label?: string;
}

export interface ExportKdnaProposalFromDraftRequest {
  out_dir: string;
  rationale?: string;
}

export interface ExportKdnaProposalResponse {
  ok: boolean;
  format?: string;
  proposal_path?: string;
  proposal_id?: string;
  auto_apply_allowed?: boolean;
  operations_count?: number;
  code?: string;
  error?: string;
  detail?: string;
}

async function sidecarJsonFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const { httpBase, authToken } = getSidecarReadConnection();
  const token = authToken();
  const headers = new Headers(init.headers);
  if (token) headers.set("X-Kdna-Work-Token", token);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await globalThis.fetch(`${httpBase}${path}`, {
    ...init,
    headers,
  });
  const text = typeof response.text === "function" ? await response.text() : "";
  if (!text) {
    return { ok: response.ok } as T;
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    return { ok: false, error: text } as T;
  }
}

/**
 * Export a standalone ``kdna.proposal/1.0.0`` document directly without modifying
 * the underlying ``.kdna`` asset on disk.
 */
export function exportKdnaProposalDirect(
  req: ExportKdnaProposalDirectRequest,
): Promise<ExportKdnaProposalResponse> {
  return sidecarJsonFetch<ExportKdnaProposalResponse>(
    "/v1/kdna/feedback/export-proposal",
    {
      method: "POST",
      body: JSON.stringify(req),
    },
  );
}

/**
 * Export an existing server-side feedback draft as a ``kdna.proposal/1.0.0`` file.
 */
export function exportKdnaProposalFromDraft(
  proposalId: string,
  req: ExportKdnaProposalFromDraftRequest,
): Promise<ExportKdnaProposalResponse> {
  return sidecarJsonFetch<ExportKdnaProposalResponse>(
    `/v1/kdna/feedback/proposals/${encodeURIComponent(proposalId)}/export-proposal`,
    {
      method: "POST",
      body: JSON.stringify(req),
    },
  );
}

/**
 * Request a dry-run checkpoint rewind preview for a specific restore mode.
 */
export function previewTurnCheckpointRewindWithMode(
  checkpointId: string,
  restoreMode: RestoreMode = "files_only",
): Promise<TurnCheckpointRewindPreview> {
  return sidecarJsonFetch<TurnCheckpointRewindPreview>(
    `/v1/recovery/turn-checkpoints/${encodeURIComponent(checkpointId)}/preview`,
    {
      method: "POST",
      body: JSON.stringify({ restore_mode: restoreMode }),
    },
  );
}
