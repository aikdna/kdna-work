import type { ProjectDetail, ProjectOwnerDelivery } from "../api";

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  (globalThis as any).__COWORKER_HTTP__ ||
  (import.meta as any).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  (globalThis as any).__COWORKER_API_TOKEN__ ||
  (import.meta as any).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

const deliverableFetch = (path: string, init: RequestInit = {}): Promise<Response> => {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(`${httpBase()}${path}`, { ...init, headers });
};

export interface ReviewEvidenceChip {
  short_id: string;
  raw_call_id: string;
  tool_name: string;
  kind: string;
  target_path: string;
  sha256: string;
  bytes: number;
  summary_zh: string;
  summary_en: string;
}

export interface DeliverableReviewCheck {
  criterion: string;
  method: "execution" | "inspection" | string;
  expected: string;
  observed: string;
  evidence_ids: string[];
  evidence_short_ids: string[];
  verified: boolean;
}

export interface DeliverableReviewDetail {
  status:
    | "not_reviewed"
    | "in_progress"
    | "unverified"
    | "assessment_recorded"
    | "needs_work"
    | "member_accepted";
  evidence_linked: boolean;
  reviewer_name: string;
  reviewer_session: string;
  review_task_id: string;
  verdict: string;
  link_reason: string | null;
  link_reason_text: string;
  verified_check_count: number;
  total_check_count: number;
  checks: DeliverableReviewCheck[];
  findings: string[];
  evidence_catalog: ReviewEvidenceChip[];
}

export interface DiffLine {
  kind: "context" | "add" | "remove";
  old_line: number | null;
  new_line: number | null;
  text: string;
}

export interface DiffHunk {
  header: string;
  old_start: number;
  old_count: number;
  new_start: number;
  new_count: number;
  lines: DiffLine[];
}

export interface DeliverableDiff {
  available: boolean;
  reason: string;
  from_revision_id: string;
  to_revision_id: string;
  from_draft_number: number;
  to_draft_number: number;
  from_label_zh: string;
  to_label_zh: string;
  from_label_en: string;
  to_label_en: string;
  from_sha256: string;
  to_sha256: string;
  added_lines: number;
  removed_lines: number;
  unchanged_lines: number;
  unified_diff: string;
  hunks: DiffHunk[];
  summary_zh: string;
  summary_en: string;
}

export type DeliverableDecisionAction = "accept" | "return" | "rollback";

export interface DeliverableRevisionDecision {
  id: string;
  seq?: number;
  at: number;
  source: "deliverable_decision" | "owner_delivery" | string;
  deliverable_id: string;
  action: DeliverableDecisionAction;
  revision_id: string;
  attempt_id: string;
  sha256: string;
  task_id: string;
  draft_number: number;
  draft_label_zh: string;
  draft_label_en: string;
  feedback: string;
  from_revision_id: string;
  from_sha256: string;
  decided_by: "user";
}

export interface DeliverableRevision {
  deliverable_id: string;
  revision_id: string;
  artifact_id: string;
  attempt_id: string;
  attempt: string;
  attempt_number: number;
  task_id: string;
  task_title: string;
  draft_number: number;
  draft_label_zh: string;
  draft_label_en: string;
  revision_number: number;
  name: string;
  path: string;
  sha256: string;
  artifact_sha256: string;
  report_sha256: string;
  review_token: string;
  author_id: string;
  author_name: string;
  delivered_at: number;
  owner_delivery_status: string;
  review: DeliverableReviewDetail;
  diff_from_previous: DeliverableDiff | null;
  is_latest_active: boolean;
  stack_role: "latest_active" | "rolled_back_active" | "superseded";
  collapsed_by_default: boolean;
  decision: DeliverableRevisionDecision | null;
  allowed_actions: DeliverableDecisionAction[];
  draft?: { path: string; bytes: number };
}

export interface DeliverableStack {
  deliverable_id: string;
  project_id: string;
  name: string;
  path: string;
  revision_count: number;
  superseded_count: number;
  stack_status: "pending" | "accepted" | "returned" | "rolled_back" | "awaiting_review" | "recorded";
  needs_owner_decision: boolean;
  active_revision_id: string;
  active_attempt_id: string;
  active_sha256: string;
  active_draft_number: number;
  latest_revision_id: string;
  latest_draft_number: number;
  active_revision: DeliverableRevision;
  revisions: DeliverableRevision[];
  superseded_revisions: DeliverableRevision[];
  latest_decision: DeliverableRevisionDecision | null;
  decision_history: DeliverableRevisionDecision[];
}

export interface PendingDeliverableDecision {
  deliverable_id: string;
  name: string;
  path: string;
  revision_id: string;
  attempt_id: string;
  sha256: string;
  task_id: string;
  draft_number: number;
  draft_label_zh: string;
  draft_label_en: string;
  author_name: string;
  delivered_at: number;
  review_status: string;
  evidence_linked: boolean;
  superseded_count: number;
}

export interface ProjectDeliverablesResponse {
  ok: boolean;
  project_id: string;
  stacks: DeliverableStack[];
  pending_decisions: PendingDeliverableDecision[];
  pending_count: number;
  total_deliverables: number;
  total_revisions: number;
  superseded_draft_count: number;
  collapsed_noise_count: number;
  code?: string;
  error?: string;
}

export interface DeliverableRevisionContent {
  deliverable_id: string;
  revision_id: string;
  attempt_id: string;
  draft_number: number;
  name: string;
  sha256: string;
  size_bytes: number;
  text: string | null;
  is_text: boolean;
  decode_error: string;
}

export interface DeliverableDecisionInput {
  action: DeliverableDecisionAction;
  revision_id: string;
  attempt_id: string;
  sha256: string;
  feedback?: string;
}

export interface DeliverableDecisionResult {
  decision: DeliverableRevisionDecision;
  idempotent: boolean;
  stack: DeliverableStack;
}

export async function getProjectDeliverables(
  projectId: string,
  includeDiff = true,
): Promise<ProjectDeliverablesResponse> {
  const query = includeDiff ? "?include_diff=true" : "?include_diff=false";
  const res = await deliverableFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/deliverables${query}`,
    { cache: "no-store" },
  );
  const body = (await res.json().catch(() => ({}))) as ProjectDeliverablesResponse;
  if (!res.ok || body.ok !== true) {
    throw new Error(body.code || body.error || "project_deliverables_unavailable");
  }
  return body;
}

export async function getDeliverableDiff(
  projectId: string,
  deliverableId: string,
  params?: { from_revision_id?: string; to_revision_id?: string; context_lines?: number },
): Promise<DeliverableDiff> {
  const search = new URLSearchParams();
  if (params?.from_revision_id) search.set("from_revision_id", params.from_revision_id);
  if (params?.to_revision_id) search.set("to_revision_id", params.to_revision_id);
  if (typeof params?.context_lines === "number") search.set("context_lines", String(params.context_lines));
  const qs = search.toString() ? `?${search.toString()}` : "";
  const res = await deliverableFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/deliverables/${encodeURIComponent(deliverableId)}/diff${qs}`,
    { cache: "no-store" },
  );
  const body = (await res.json().catch(() => ({}))) as { ok?: boolean; diff?: DeliverableDiff; code?: string; error?: string };
  if (!res.ok || body.ok !== true || !body.diff) {
    throw new Error(body.code || body.error || "project_deliverable_diff_unavailable");
  }
  return body.diff;
}

export async function getDeliverableRevisionContent(
  projectId: string,
  deliverableId: string,
  revisionId: string,
): Promise<DeliverableRevisionContent> {
  const res = await deliverableFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/deliverables/${encodeURIComponent(deliverableId)}/revisions/${encodeURIComponent(revisionId)}/content`,
    { cache: "no-store" },
  );
  const body = (await res.json().catch(() => ({}))) as {
    ok?: boolean;
    revision?: DeliverableRevisionContent;
    code?: string;
    error?: string;
  };
  if (!res.ok || body.ok !== true || !body.revision) {
    throw new Error(body.code || body.error || "project_deliverable_content_unavailable");
  }
  return body.revision;
}

export async function decideDeliverableRevision(
  projectId: string,
  deliverableId: string,
  payload: DeliverableDecisionInput,
): Promise<DeliverableDecisionResult> {
  const res = await deliverableFetch(
    `/v1/projects/${encodeURIComponent(projectId)}/deliverables/${encodeURIComponent(deliverableId)}/decision`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      cache: "no-store",
      body: JSON.stringify({
        action: payload.action,
        revision_id: payload.revision_id,
        attempt_id: payload.attempt_id,
        sha256: payload.sha256,
        feedback: (payload.feedback || "").trim(),
      }),
    },
  );
  const body = (await res.json().catch(() => ({}))) as {
    ok?: boolean;
    decision?: DeliverableRevisionDecision;
    idempotent?: boolean;
    stack?: DeliverableStack;
    code?: string;
    error?: string;
  };
  if (!res.ok || body.ok !== true || !body.decision || !body.stack) {
    throw new Error(body.code || body.error || "project_deliverable_unconfirmed");
  }
  return {
    decision: body.decision,
    idempotent: Boolean(body.idempotent),
    stack: body.stack,
  };
}

/**
 * Extract host-verified evidence chips from a task's review payload (either server-computed
 * `evidence_catalog` or reconstructed deterministically from `review.evidence`).
 */
export function extractReviewEvidenceChips(reviewRecord: Record<string, any> | undefined): ReviewEvidenceChip[] {
  if (!reviewRecord || typeof reviewRecord !== "object") return [];
  const catalog = reviewRecord.evidence_catalog;
  if (Array.isArray(catalog) && catalog.length > 0) {
    return catalog
      .filter((item): item is ReviewEvidenceChip => Boolean(item && typeof item === "object" && typeof item.short_id === "string"))
      .map((item) => ({
        short_id: item.short_id,
        raw_call_id: String(item.raw_call_id || ""),
        tool_name: String(item.tool_name || item.kind || "tool"),
        kind: String(item.kind || ""),
        target_path: String(item.target_path || ""),
        sha256: String(item.sha256 || ""),
        bytes: typeof item.bytes === "number" ? item.bytes : 0,
        summary_zh: String(item.summary_zh || item.target_path || item.short_id),
        summary_en: String(item.summary_en || item.target_path || item.short_id),
      }));
  }
  const evidence = reviewRecord.evidence;
  if (!evidence || typeof evidence !== "object" || Array.isArray(evidence)) return [];
  const chips: ReviewEvidenceChip[] = [];
  let ordinal = 1;
  for (const [rawCallId, entry] of Object.entries(evidence as Record<string, any>)) {
    if (!entry || typeof entry !== "object") continue;
    const shortId = typeof entry.short_id === "string" && entry.short_id ? entry.short_id : `E${ordinal}`;
    ordinal += 1;
    const kind = String(entry.kind || "");
    const targetPath = String(entry.target_path || entry.path || entry.command || entry.target || "");
    chips.push({
      short_id: shortId,
      raw_call_id: rawCallId,
      tool_name: String(entry.tool_name || (kind === "command" ? "run_shell" : kind === "project_preview" ? "project_preview" : "read_file")),
      kind,
      target_path: targetPath,
      sha256: String(entry.sha256 || ""),
      bytes: typeof entry.bytes === "number" ? entry.bytes : 0,
      summary_zh: String(
        entry.summary_zh ||
          (kind === "source_read"
            ? `读取交付稿「${targetPath}」`
            : kind === "command"
              ? `执行核验命令：${targetPath}`
              : targetPath || shortId),
      ),
      summary_en: String(
        entry.summary_en ||
          (kind === "source_read"
            ? `Read draft '${targetPath}'`
            : kind === "command"
              ? `Ran command: ${targetPath}`
              : targetPath || shortId),
      ),
    });
  }
  return chips;
}

/**
 * Fallback client-side projection from ProjectDetail + owner_deliveries when the dedicated
 * /deliverables endpoint is unavailable or still loading.
 */
export function buildDeliverableStacksFromDetail(
  detail: ProjectDetail,
  rows?: ProjectOwnerDelivery[],
): DeliverableStack[] {
  const sourceRows = rows ?? detail.owner_deliveries ?? [];
  if (!sourceRows.length) return [];
  const grouped = new Map<string, ProjectOwnerDelivery[]>();
  for (const row of sourceRows) {
    const key = row.draft?.path || row.name || row.artifact_id;
    const bucket = grouped.get(key) || [];
    bucket.push(row);
    grouped.set(key, bucket);
  }
  const stacks: DeliverableStack[] = [];
  for (const [groupKey, groupRows] of grouped.entries()) {
    const ordered = [...groupRows].sort(
      (a, b) =>
        (a.delivered_at || 0) - (b.delivered_at || 0) ||
        a.revision_number - b.revision_number ||
        a.attempt_number - b.attempt_number,
    );
    const deliverableId = `local-${detail.project.id}-${groupKey}`;
    const revisions: DeliverableRevision[] = ordered.map((row, idx) => {
      const draftNumber = idx + 1;
      const reviewTask = row.review.task_id
        ? detail.project.tasks.find((t) => t.id === row.review.task_id)
        : detail.project.tasks.find((t) => t.id === row.task_id);
      const reviewRecord = reviewTask?.review as Record<string, any> | undefined;
      const chips = extractReviewEvidenceChips(reviewRecord);
      const isLatest = idx === ordered.length - 1;
      const isSuperseded = row.status === "superseded";
      const isActive = !isSuperseded && isLatest;
      return {
        deliverable_id: deliverableId,
        revision_id: row.artifact_id,
        artifact_id: row.artifact_id,
        attempt_id: row.attempt,
        attempt: row.attempt,
        attempt_number: row.attempt_number,
        task_id: row.task_id,
        task_title: row.task_title,
        draft_number: draftNumber,
        draft_label_zh: `第 ${draftNumber} 稿`,
        draft_label_en: `Draft ${draftNumber}`,
        revision_number: row.revision_number,
        name: row.name,
        path: groupKey,
        sha256: row.artifact_sha256,
        artifact_sha256: row.artifact_sha256,
        report_sha256: row.report_sha256,
        review_token: row.review_token,
        author_id: row.author_id,
        author_name: row.author_name,
        delivered_at: row.delivered_at,
        owner_delivery_status: row.status,
        review: {
          status: row.review.status,
          evidence_linked: row.review.status === "assessment_recorded" || Boolean(reviewRecord?.evidence_linked),
          reviewer_name: row.review.reviewer_name || "",
          reviewer_session: row.review.reviewer_session || "",
          review_task_id: row.review.task_id || "",
          verdict: String(reviewRecord?.verdict || ""),
          link_reason: (reviewRecord?.link_reason as string | null) ?? null,
          link_reason_text: String(reviewRecord?.link_reason_text || ""),
          verified_check_count: Array.isArray(reviewRecord?.checks) && reviewRecord?.evidence_linked ? reviewRecord.checks.length : 0,
          total_check_count: Array.isArray(reviewRecord?.checks) ? reviewRecord.checks.length : 0,
          checks: [],
          findings: Array.isArray(reviewRecord?.findings) ? reviewRecord.findings.filter((f): f is string => typeof f === "string") : [],
          evidence_catalog: chips,
        },
        diff_from_previous: null,
        is_latest_active: isActive,
        stack_role: isSuperseded ? "superseded" : "latest_active",
        collapsed_by_default: isSuperseded,
        decision: row.decision
          ? {
              id: row.decision.id,
              at: row.decision.at,
              source: "owner_delivery",
              deliverable_id: deliverableId,
              action: row.decision.verdict,
              revision_id: row.artifact_id,
              attempt_id: row.attempt,
              sha256: row.artifact_sha256,
              task_id: row.task_id,
              draft_number: draftNumber,
              draft_label_zh: `第 ${draftNumber} 稿`,
              draft_label_en: `Draft ${draftNumber}`,
              feedback: row.decision.feedback,
              from_revision_id: "",
              from_sha256: "",
              decided_by: "user",
            }
          : null,
        allowed_actions: row.status === "pending" ? ["accept", "return"] : isSuperseded ? ["rollback"] : [],
        draft: row.draft,
      };
    });
    const activeRevision =
      [...revisions].reverse().find((rev) => rev.stack_role !== "superseded") || revisions[revisions.length - 1];
    const supersededRevisions = revisions.filter((rev) => rev.revision_id !== activeRevision.revision_id);
    const stackStatus =
      activeRevision.owner_delivery_status === "accepted"
        ? "accepted"
        : activeRevision.owner_delivery_status === "returned"
          ? "returned"
          : activeRevision.owner_delivery_status === "awaiting_review"
            ? "awaiting_review"
            : activeRevision.owner_delivery_status === "pending"
              ? "pending"
              : "recorded";
    stacks.push({
      deliverable_id: deliverableId,
      project_id: detail.project.id,
      name: activeRevision.name,
      path: groupKey,
      revision_count: revisions.length,
      superseded_count: supersededRevisions.length,
      stack_status: stackStatus,
      needs_owner_decision: stackStatus === "pending",
      active_revision_id: activeRevision.revision_id,
      active_attempt_id: activeRevision.attempt_id,
      active_sha256: activeRevision.sha256,
      active_draft_number: activeRevision.draft_number,
      latest_revision_id: revisions[revisions.length - 1].revision_id,
      latest_draft_number: revisions[revisions.length - 1].draft_number,
      active_revision: activeRevision,
      revisions,
      superseded_revisions: supersededRevisions,
      latest_decision: activeRevision.decision,
      decision_history: revisions.map((r) => r.decision).filter((d): d is DeliverableRevisionDecision => Boolean(d)),
    });
  }
  return stacks;
}
