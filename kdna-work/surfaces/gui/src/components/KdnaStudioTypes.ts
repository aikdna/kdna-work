import type { KdnaCandidate } from "../api";

export type StudioReplacementLimit = { trigger: string; limit: string; replacement: string };

/** Frontend design documents. A real save is tracked separately from preview versions. */
export type StudioIssue = {
  id: string; question: string; judgment: string; why: string; conditions: string; source: string;
  form?: "rule" | "conclusion";
  material_source_digest?: string;
  replacement_limit?: StudioReplacementLimit;
};
export type RealSaveReceipt = {
  asset_id: string;
  version: string;
  title: string;
  file: string;
  sha256: string;
  library_root?: string;
  /** The version this receipt was revised from (latest revision only). */
  revision_from?: string;
  /** Revision mapping notes, persisted with the receipt so a remount keeps them. */
  mapping_notes?: string[];
  saved_at: string;
};

/** A non-secret link between a draft and its protected personal asset. */
export type PersonalSaveReceipt = {
  asset_id: string;
  version: string;
  /** Plaintext index label; never key material. */
  label?: string;
  at?: string;
};

export type StudioDocument = {
  example?: boolean;
  id: string; title: string; summary: string; domain: string; domains?: string[];
  relation: "mine" | "collected" | "research";
  stage: "draft" | "saved"; version: string; updated: string;
  author: string; source: string; issues: StudioIssue[]; changes: string[];
  /** Stable real-library coordinate, assigned once before the first create. */
  assetId?: string;
  /** Present only after the native create + install actually succeeded. */
  realSave?: RealSaveReceipt;
  /** Present only after a protected personal create/revision actually succeeded. */
  personalSave?: PersonalSaveReceipt;
};
export type StudioRevisionDocument = StudioDocument & {
  withdrawn_judgment_ids?: string[];
  replacement_limit_edits?: string[];
};
export type StudioEntry = "materials" | "personal" | "interview" | "research";
export type StudioChoice = "conclusion" | "situation" | "context" | "uncertain" | "other";
export type StudioMaterialReview = {
  title: string;
  status: "loading" | "ready" | "error";
  candidates: KdnaCandidate[];
  rejected: number[];
  digest?: string;
  error?: string;
};
export type StudioSession = {
  id: string; entry: StudioEntry; intent: string; example: boolean;
  document: StudioDocument; materials: string[]; notes: string[];
  choice?: StudioChoice; confirmedChoice?: StudioChoice; skipped?: boolean;
  materialReview?: StudioMaterialReview;
};
