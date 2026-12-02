import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ASSISTANT_CONTEXT_CHANGED, WALL_CHANGED } from "../api";
import { blankJourneyAnswers, type JourneyAnswers } from "./KdnaJourneyModel";
import type { StudioDocument } from "./KdnaStudioTypes";

export type JourneyPreviewState = {
  status: "new" | "progress" | "deferred" | "complete";
  step: number;
  answers: JourneyAnswers;
  documentId: string;
  documents: StudioDocument[];
  /** Sidebar visibility only; hiding never changes the document or its versions. */
  sidebarHidden?: boolean;
  /** A display label supplied by the host, never an absolute workspace path. */
  workspaceOrigin: string;
};
export type JourneyPreviewController = {
  state: JourneyPreviewState;
  ready: boolean;
  persistence: "account" | "window" | "unavailable";
  storageError: "read" | "save" | null;
  update: (fn: (previous: JourneyPreviewState) => JourneyPreviewState, options?: {preserveOnFailure?: boolean}) => boolean;
};
type Inputs = { ownerId: string | null; runtimeScope: string; ready: boolean; workspace: string };
type Binding = Inputs;
type Entry = {
  binding: Binding;
  state: JourneyPreviewState;
  persistence: JourneyPreviewController["persistence"];
  storageError: JourneyPreviewController["storageError"];
  writeBlocked: boolean;
};

const PREFIX = "kdnawork:kdna-exploration-preview:";
const MAX_RECORD_CHARS = 1_000_000;
const TOPICS = ["first", "ambiguity", "directions", "presentation", "disagreement", "principle"];
const STATE_KEYS = ["status", "step", "answers", "documentId", "documents", "workspaceOrigin"];
const ANSWER_KEYS = ["scope", "customScope", "first", "ambiguity", "directions", "flexibleDirections", "presentation", "ownPresentation", "disagreement", "exception", "ownException", "principle", "title", "edits", "removed"];
const DOCUMENT_KEYS = ["id", "title", "summary", "domain", "relation", "stage", "version", "updated", "author", "source", "issues", "changes"];
const PERSONAL_SAVE_KEYS = ["asset_id", "version"];
const ISSUE_KEYS = ["id", "question", "judgment", "why", "conditions", "source"];
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value) && (Object.getPrototypeOf(value) === Object.prototype || Object.getPrototypeOf(value) === null);
const keys = (value: Record<string, unknown>, required: string[], optional: string[] = []) => required.every(key => Object.prototype.hasOwnProperty.call(value, key)) && Object.keys(value).every(key => required.includes(key) || optional.includes(key));
const text = (value: unknown, maximum = 8000): value is string => typeof value === "string" && value.length <= maximum && !/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(value);
const identifier = (value: unknown): value is string => text(value, 160) && /^[a-zA-Z0-9][a-zA-Z0-9._:-]*$/.test(value);
const oneOf = (value: unknown, choices: string[]) => typeof value === "string" && choices.includes(value);
const strings = (value: unknown, count: number, size = 8000): value is string[] => Array.isArray(value) && value.length <= count && value.every(item => text(item, size));
const label = (value: unknown): value is string => text(value, 256) && !/[\\/]/.test(value);
const validOwner = (value: string | null) => value === null || /^sa-[a-f0-9]{32}$/.test(value);
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

function validAnswers(value: unknown): value is JourneyAnswers {
  if (!record(value) || !keys(value, ANSWER_KEYS)) return false;
  const enums: Record<string, string[]> = {
    scope: ["", "writing", "research", "design", "planning", "other"],
    first: ["", "action", "evidence", "discovery"],
    ambiguity: ["", "sample", "questions", "directions"],
    presentation: ["", "conclusion", "context", "comparison", "other"],
    disagreement: ["", "direct", "example"],
    exception: ["", "hurry", "research", "other", "unsure"],
  };
  if (!Object.entries(enums).every(([key, values]) => oneOf(value[key], values))) return false;
  if (!["customScope", "ownPresentation", "ownException", "principle"].every(key => text(value[key])) || !text(value.title, 200)) return false;
  if (value.directions !== null && (!Number.isInteger(value.directions) || ![1, 2, 3].includes(value.directions as number))) return false;
  if (typeof value.flexibleDirections !== "boolean" || !record(value.edits) || Object.keys(value.edits).length > 6) return false;
  if (!Object.entries(value.edits).every(([key, content]) => TOPICS.includes(key) && text(content))) return false;
  return strings(value.removed, 6, 32) && new Set(value.removed).size === value.removed.length && value.removed.every(key => TOPICS.includes(key));
}

function validPersonalSave(value: unknown): boolean {
  return record(value)
    && keys(value, PERSONAL_SAVE_KEYS, ["label", "at"])
    && identifier(value.asset_id)
    && /^asset:work:[a-zA-Z0-9-]+$/.test(value.asset_id)
    && text(value.version, 80)
    && !!value.version.trim()
    && (value.label === undefined || (text(value.label, 200) && !!value.label.trim()))
    && (value.at === undefined || text(value.at, 200));
}

function validDocument(value: unknown): value is StudioDocument {
  if (!record(value) || !keys(value, DOCUMENT_KEYS, ["domains", "example", "personalSave"])) return false;
  if (!identifier(value.id) || !text(value.title, 200) || !value.title.trim() || !text(value.summary)) return false;
  if (!text(value.domain) || (value.domains !== undefined && !strings(value.domains, 12))) return false;
  if (!oneOf(value.relation, ["mine", "collected", "research"]) || !oneOf(value.stage, ["draft", "saved"])) return false;
  if (!text(value.version, 80) || !value.version.trim() || !text(value.updated, 200) || !text(value.author, 300) || !text(value.source, 40000)) return false;
  if (value.personalSave !== undefined && !validPersonalSave(value.personalSave)) return false;
  if (value.example !== undefined && value.example !== false) return false;
  if (!strings(value.changes, 100, 2000) || !Array.isArray(value.issues) || value.issues.length > 48) return false;
  const ids = new Set<string>();
  return value.issues.every(issue => {
    if (!record(issue) || !keys(issue, ISSUE_KEYS) || !identifier(issue.id) || ids.has(issue.id)) return false;
    ids.add(issue.id);
    return ISSUE_KEYS.slice(1).every(key => text(issue[key], key === "source" ? 40000 : key === "conditions" ? 20000 : 8000));
  });
}

function parseState(value: unknown): JourneyPreviewState | null {
  if (!record(value) || !keys(value, STATE_KEYS, ["sidebarHidden"]) || !oneOf(value.status, ["new", "progress", "deferred", "complete"])) return null;
  if (Object.prototype.hasOwnProperty.call(value, "sidebarHidden") && typeof value.sidebarHidden !== "boolean") return null;
  if (!Number.isInteger(value.step) || (value.step as number) < 0 || (value.step as number) > 8 || !validAnswers(value.answers)) return null;
  if (value.documentId !== "" && !identifier(value.documentId)) return null;
  if (!label(value.workspaceOrigin) || !Array.isArray(value.documents) || value.documents.length > 24 || !value.documents.every(validDocument)) return null;
  const versions = new Set<string>();
  for (const document of value.documents) {
    if (!value.documentId || document.id !== value.documentId || versions.has(document.version)) return null;
    versions.add(document.version);
  }
  if (value.status === "complete" && (!value.documentId || !value.documents.length)) return null;
  if (JSON.stringify(value).length > MAX_RECORD_CHARS) return null;
  return clone({ ...value, sidebarHidden: value.sidebarHidden ?? false }) as JourneyPreviewState;
}

function emptyState(workspace: string): JourneyPreviewState {
  return { status: "new", step: 0, answers: blankJourneyAnswers(), documentId: "", documents: [], sidebarHidden: false, workspaceOrigin: label(workspace) ? workspace : "" };
}

/** Browser-local preview only. Completion is a finished journey, not content approval or task adoption.
 * Identity comes from the authenticated host; runtimeScope is only an in-memory freshness guard.
 * Unknown/corrupt records remain untouched. No protocol, file, model or task APIs are called.
 */
export function useKdnaJourneyPreview(inputs: Inputs): JourneyPreviewController {
  const bindingRef = useRef<Binding | null>(null);
  const previous = bindingRef.current;
  if (!previous || previous.ownerId !== inputs.ownerId || previous.runtimeScope !== inputs.runtimeScope || previous.ready !== inputs.ready || previous.workspace !== inputs.workspace) {
    bindingRef.current = { ...inputs };
  }
  const binding = bindingRef.current!;
  const live = useRef<Entry | null>(null);
  const held = useRef<Entry | null>(null);
  const revoked = useRef<Binding | null>(null);
  const [entry, setEntry] = useState<Entry | null>(null);

  useLayoutEffect(() => {
    live.current = null;
    if (!binding.ready || !validOwner(binding.ownerId) || revoked.current === binding) { setEntry(null); return; }
    let next: Entry = { binding, state: emptyState(binding.workspace), persistence: binding.ownerId ? "account" : "window", storageError: null, writeBlocked: false };
    // Preserve unsaved same-account work through a workspace change, without leaking it to another owner.
    const memory = held.current;
    if (binding.ownerId && memory?.binding.ownerId === binding.ownerId && memory.storageError) next = { ...memory, binding };
    else if (binding.ownerId) {
      try {
        const raw = localStorage.getItem(PREFIX + binding.ownerId);
        if (raw !== null) {
          if (raw.length > MAX_RECORD_CHARS) throw new Error("invalid-preview");
          const stored: unknown = JSON.parse(raw);
          if (!record(stored) || !keys(stored, ["schema", "ownerId", "state"]) || stored.schema !== 1 || stored.ownerId !== binding.ownerId) throw new Error("invalid-preview");
          const state = parseState(stored.state);
          if (!state) throw new Error("invalid-preview");
          next.state = state;
        }
      } catch {
        next = { ...next, persistence: "unavailable", storageError: "read", writeBlocked: true };
      }
    }
    if (bindingRef.current !== binding || revoked.current === binding) return;
    live.current = next; held.current = next; setEntry(next);
    return () => { if (live.current?.binding === binding) live.current = null; };
  }, [binding]);

  useEffect(() => {
    const invalidate = () => {
      revoked.current = bindingRef.current;
      live.current = null; held.current = null; setEntry(null);
    };
    window.addEventListener(WALL_CHANGED, invalidate);
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED, invalidate);
    return () => {
      live.current = null; held.current = null;
      window.removeEventListener(WALL_CHANGED, invalidate);
      window.removeEventListener(ASSISTANT_CONTEXT_CHANGED, invalidate);
    };
  }, []);

  const update = useCallback((fn: (state: JourneyPreviewState) => JourneyPreviewState, options?: {preserveOnFailure?: boolean}) => {
    const current = live.current;
    if (!current || current.binding !== binding || bindingRef.current !== binding || !binding.ready || revoked.current === binding) return false;
    let next = current;
    try {
      const state = parseState(fn(clone(current.state)));
      if (!state) throw new Error("invalid-preview");
      if (live.current !== current || bindingRef.current !== binding || revoked.current === binding) return false;
      next = { ...current, state };
      if (binding.ownerId && !current.writeBlocked) {
        const serialized = JSON.stringify({ schema: 1, ownerId: binding.ownerId, state });
        if (serialized.length > MAX_RECORD_CHARS) throw new Error("invalid-preview");
        try {
          localStorage.setItem(PREFIX + binding.ownerId, serialized);
          next = { ...next, persistence: "account", storageError: null };
        } catch {
          next = { ...next, persistence: "unavailable", storageError: "save" };
        }
      }
    } catch {
      next = { ...current, persistence: "unavailable", storageError: current.writeBlocked ? "read" : "save" };
    }
    // Saving a version is atomic: a failed write must not reserve its version or replace the sidebar copy.
    // Ordinary exploration input keeps its unsaved memory so it can continue after a storage failure.
    if (next.storageError && options?.preserveOnFailure) next = {...next,state:current.state};
    if (live.current !== current || bindingRef.current !== binding || revoked.current === binding) return false;
    live.current = next; held.current = next; setEntry(next);
    return next.state !== current.state && !next.storageError;
  }, [binding]);

  const visible = inputs.ready && entry?.binding === binding && live.current === entry && revoked.current !== binding ? entry : null;
  return {
    state: visible ? clone(visible.state) : emptyState(inputs.workspace),
    ready: !!visible,
    persistence: visible ? visible.persistence : "unavailable",
    storageError: visible ? visible.storageError : null,
    update,
  };
}
