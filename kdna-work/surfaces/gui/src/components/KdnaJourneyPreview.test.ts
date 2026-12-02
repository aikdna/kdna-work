import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ASSISTANT_CONTEXT_CHANGED, WALL_CHANGED } from "../api";
import { blankJourneyAnswers, buildJourneyDocument } from "./KdnaJourneyModel";
import { useKdnaJourneyPreview, type JourneyPreviewState } from "./KdnaJourneyPreview";
import type { StudioDocument } from "./KdnaStudioTypes";

vi.mock("../api", () => ({ WALL_CHANGED: "test:wall-changed", ASSISTANT_CONTEXT_CHANGED: "test:assistant-context-changed" }));

type Inputs = Parameters<typeof useKdnaJourneyPreview>[0];
const A = "sa-" + "a".repeat(32);
const B = "sa-" + "b".repeat(32);
const key = (owner: string) => "kdnawork:kdna-exploration-preview:" + owner;
const initial: Inputs = { ownerId: A, runtimeScope: "freshness-A:0:workspace-A", ready: true, workspace: "My work" };
let values: Map<string, string>;
let storage: Storage;

beforeEach(() => {
  values = new Map();
  storage = {
    getItem: vi.fn((name: string) => values.get(name) ?? null),
    setItem: vi.fn((name: string, value: string) => { values.set(name, String(value)); }),
    removeItem: vi.fn((name: string) => { values.delete(name); }),
    clear: vi.fn(() => values.clear()),
    key: index => [...values.keys()][index] ?? null,
    get length() { return values.size; },
  };
  vi.stubGlobal("localStorage", storage);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function state(patch: Partial<JourneyPreviewState> = {}): JourneyPreviewState {
  return { status: "new", step: 0, answers: blankJourneyAnswers(), documentId: "", documents: [], workspaceOrigin: "My work", ...patch };
}
function document(version = "0.1"): StudioDocument {
  return { id: "personal-judgment", title: "My judgment", summary: "A gift from the answers provided.", domain: "writing", relation: "mine", stage: "draft", version,
    updated: "Now", author: "Me", source: "Guided answers; no task adoption.", example: false,
    issues: [{ id: "first", question: "Where to begin?", judgment: "Start with evidence.", why: "The supplied choice.", conditions: "", source: "My answer." }], changes: [] };
}
function seed(owner: string, content: JourneyPreviewState) {
  const raw = JSON.stringify({ schema: 1, ownerId: owner, state: content }); values.set(key(owner), raw); return raw;
}
function mount(patch: Partial<Inputs> = {}) {
  return renderHook((props: Inputs) => useKdnaJourneyPreview(props), { initialProps: { ...initial, ...patch } });
}

describe("account-owned KDNA journey preview", () => {
  it("does not read, write or expose account content before the host is ready", () => {
    seed(A, state({ status: "progress", step: 3, answers: { ...blankJourneyAnswers(), principle: "Private A" } }));
    const view = mount({ ready: false });
    const premature = view.result.current.update;
    expect(view.result.current.ready).toBe(false);
    expect(view.result.current.state.answers.principle).toBe("");
    act(() => { expect(premature(previous => ({ ...previous, status: "complete" }))).toBe(false); });
    expect(storage.getItem).not.toHaveBeenCalled(); expect(storage.setItem).not.toHaveBeenCalled();
    view.rerender(initial);
    expect(view.result.current.ready).toBe(true);
    expect(view.result.current.state.answers.principle).toBe("Private A");
    expect(storage.setItem).not.toHaveBeenCalled();
    view.rerender({ ...initial, ready: false });
    expect(view.result.current.ready).toBe(false); expect(view.result.current.state.answers.principle).toBe("");
  });

  it("restores the gift and its versions on reopening without persisting the runtime scope", () => {
    const view = mount();
    act(() => { expect(view.result.current.update(previous => ({ ...previous, status: "complete", step: 8,
      answers: { ...previous.answers, first: "evidence", title: "My judgment" },
      documentId: "personal-judgment", documents: [document(), document("0.2")] }))).toBe(true); });
    expect(view.result.current.persistence).toBe("account");
    const raw = values.get(key(A))!;
    expect(raw).not.toContain(initial.runtimeScope);
    expect(JSON.parse(raw).schema).toBe(1);
    expect(JSON.parse(raw).ownerId).toBe(A);
    view.unmount();
    const reopened = mount({ runtimeScope: "freshness-A-after-restart", workspace: "Another folder" });
    expect(reopened.result.current.state.status).toBe("complete");
    expect(reopened.result.current.state.step).toBe(8);
    expect(reopened.result.current.state.documents.map(item => item.version)).toEqual(["0.1", "0.2"]);
    expect(reopened.result.current.state.workspaceOrigin).toBe("My work");
  });

  it("defaults old schema-1 records to visible without rewriting them on read", () => {
    const oldState = state({ status: "complete", step: 8, documentId: "personal-judgment", documents: [document()] });
    const original = seed(A, oldState);
    expect(JSON.parse(original).state).not.toHaveProperty("sidebarHidden");
    const view = mount();
    expect(view.result.current.ready).toBe(true);
    expect(view.result.current.storageError).toBeNull();
    expect(view.result.current.state).toEqual({ ...oldState, sidebarHidden: false });
    expect(values.get(key(A))).toBe(original);
    expect(storage.setItem).not.toHaveBeenCalled();
  });

  it("persists sidebar visibility per account while preserving all document versions and answers", () => {
    const view = mount();
    expect(view.result.current.state.sidebarHidden).toBe(false);
    const content = state({ status: "complete", step: 8, documentId: "personal-judgment",
      documents: [document("0.2"), document()], answers: { ...blankJourneyAnswers(), principle: "Keep my reasons" } });
    act(() => { expect(view.result.current.update(() => content)).toBe(true); });
    act(() => { expect(view.result.current.update(previous => ({ ...previous, sidebarHidden: true }))).toBe(true); });
    expect(view.result.current.state).toEqual({ ...content, sidebarHidden: true });
    expect(JSON.parse(values.get(key(A))!).state).toEqual({ ...content, sidebarHidden: true });
    view.rerender({ ...initial, ownerId: B, runtimeScope: "freshness-B" });
    expect(view.result.current.state.sidebarHidden).toBe(false);
    expect(view.result.current.state.documents).toEqual([]);
    view.unmount();
    const reopened = mount();
    expect(reopened.result.current.state).toEqual({ ...content, sidebarHidden: true });
    act(() => { expect(reopened.result.current.update(previous => ({ ...previous, sidebarHidden: false }))).toBe(true); });
    expect(reopened.result.current.state).toEqual({ ...content, sidebarHidden: false });
    expect(JSON.parse(values.get(key(A))!).state).toEqual({ ...content, sidebarHidden: false });
  });

  it.each([
    { label: "string", value: "true" }, { label: "zero", value: 0 }, { label: "one", value: 1 },
    { label: "null", value: null }, { label: "array", value: [] }, { label: "object", value: {} },
  ])("preserves a stored record with invalid sidebar visibility $label", ({ value }) => {
    const raw = JSON.stringify({ schema: 1, ownerId: A, state: { ...state(), sidebarHidden: value } });
    values.set(key(A), raw);
    const view = mount();
    expect(view.result.current.storageError).toBe("read");
    expect(view.result.current.persistence).toBe("unavailable");
    expect(view.result.current.state.sidebarHidden).toBe(false);
    expect(values.get(key(A))).toBe(raw);
    expect(storage.setItem).not.toHaveBeenCalled();
  });

  it("isolates accounts and rejects old callbacks even after returning to the original account", () => {
    const view = mount();
    act(() => view.result.current.update(previous => ({ ...previous, status: "progress", answers: { ...previous.answers, principle: "A's idea" } })));
    const staleA = view.result.current.update;
    const savedA = values.get(key(A));
    view.rerender({ ...initial, ownerId: B, runtimeScope: "freshness-B" });
    expect(view.result.current.state.answers.principle).toBe("");
    const mutator = vi.fn((previous: JourneyPreviewState) => ({ ...previous, step: 7 }));
    act(() => { expect(staleA(mutator)).toBe(false); }); expect(mutator).not.toHaveBeenCalled();
    act(() => view.result.current.update(previous => ({ ...previous, status: "deferred", step: 2 })));
    expect(values.get(key(A))).toBe(savedA);
    expect(JSON.parse(values.get(key(B))!).state.status).toBe("deferred");
    view.rerender(initial);
    expect(view.result.current.state.answers.principle).toBe("A's idea");
    act(() => { expect(staleA(mutator)).toBe(false); }); expect(mutator).not.toHaveBeenCalled();
  });

  it("retains later Studio edits, custom issues, domains and version history", () => {
    const view = mount();
    const edited = { ...document("1.1+edited"), stage: "saved" as const, domains: ["Writing", "Teaching"],
      issues: [...document().issues, ...Array.from({ length: 7 }, (_, index) => ({ ...document().issues[0], id: `issue-${index}`, question: `My question ${index}` }))] };
    act(() => view.result.current.update(previous => ({ ...previous, status: "complete", step: 8,
      documentId: edited.id, documents: [document(), edited] })));
    expect(view.result.current.storageError).toBeNull();
    view.unmount();
    const reopened = mount();
    expect(reopened.result.current.state.documents[1]).toEqual(edited);
  });

  it("accepts bounded free answers after the model combines their scope, exception and source text", () => {
    const answers = { ...blankJourneyAnswers(), scope: "other", customScope: "s".repeat(8000), first: "action",
      exception: "other", ownException: "e".repeat(8000), edits: { first: "j".repeat(8000) } };
    const gift = buildJourneyDocument(answers, "en", { id: "personal-judgment", version: "0.1", updated: "Now" });
    const view = mount();
    act(() => view.result.current.update(previous => ({ ...previous, status: "complete", step: 8, answers,
      documentId: gift.id, documents: [gift] })));
    expect(view.result.current.storageError).toBeNull();
    expect(view.result.current.state.documents[0]).toEqual(gift);
  });

  it("uses runtime changes only as a callback guard, keeping the same account's stored progress", () => {
    const view = mount();
    act(() => view.result.current.update(previous => ({ ...previous, status: "progress", step: 5 })));
    const stale = view.result.current.update;
    view.rerender({ ...initial, runtimeScope: "freshness-A:0:workspace-B", workspace: "Other work" });
    expect(view.result.current.state.step).toBe(5);
    act(() => stale(previous => ({ ...previous, step: 1 })));
    expect(view.result.current.state.step).toBe(5);
    expect([...values.keys()]).toEqual([key(A)]);
  });

  it("keeps anonymous progress in memory only and never transfers it into an account", () => {
    const view = mount({ ownerId: null, runtimeScope: "anonymous-window" });
    act(() => { expect(view.result.current.update(previous => ({ ...previous, status: "deferred", step: 4 }))).toBe(true); });
    expect(view.result.current.persistence).toBe("window"); expect(view.result.current.state.step).toBe(4);
    expect(storage.getItem).not.toHaveBeenCalled(); expect(storage.setItem).not.toHaveBeenCalled();
    view.rerender({ ...initial, ownerId: null, runtimeScope: "different-anonymous-window" });
    expect(view.result.current.state.status).toBe("new");
    view.rerender(initial);
    expect(view.result.current.state.status).toBe("new"); expect(values.size).toBe(0);
  });

  const badRecords = [
    ["broken JSON", "{broken"],
    ["unsupported schema", JSON.stringify({ schema: 2, ownerId: A, state: state() })],
    ["another owner", JSON.stringify({ schema: 1, ownerId: B, state: state() })],
    ["runtime context field", JSON.stringify({ schema: 1, ownerId: A, state: state(), runtimeScope: "must-not-be-stored" })],
    ["invalid step", JSON.stringify({ schema: 1, ownerId: A, state: state({ step: 9 }) })],
    ["unknown answer", JSON.stringify({ schema: 1, ownerId: A, state: state({ answers: { ...blankJourneyAnswers(), first: "invented" } }) })],
    ["oversized answer", JSON.stringify({ schema: 1, ownerId: A, state: state({ answers: { ...blankJourneyAnswers(), principle: "x".repeat(8001) } }) })],
    ["unknown edit key", JSON.stringify({ schema: 1, ownerId: A, state: state({ answers: { ...blankJourneyAnswers(), edits: { credentials: "not-an-answer" } } }) })],
    ["absolute workspace path", JSON.stringify({ schema: 1, ownerId: A, state: state({ workspaceOrigin: "/private/workspace" }) })],
    ["fake file path", JSON.stringify({ schema: 1, ownerId: A, state: state({ status: "complete", documentId: "personal-judgment", documents: [{ ...document(), path: "/fake/personal.kdna" } as StudioDocument] }) })],
    ["completion without a document", JSON.stringify({ schema: 1, ownerId: A, state: state({ status: "complete", step: 8 }) })],
    ["oversized record", " ".repeat(1_000_001)],
  ];
  it.each(badRecords)("preserves %s without silently replacing it on later edits", (_name, raw) => {
    values.set(key(A), raw);
    const view = mount();
    expect(view.result.current.ready).toBe(true);
    expect(view.result.current.storageError).toBe("read");
    expect(view.result.current.persistence).toBe("unavailable");
    act(() => { expect(view.result.current.update(previous => ({ ...previous, status: "progress", step: 1 }))).toBe(false); });
    expect(view.result.current.state.step).toBe(1);
    expect(view.result.current.storageError).toBe("read");
    expect(values.get(key(A))).toBe(raw); expect(storage.setItem).not.toHaveBeenCalled();
  });

  it("treats denied reads as unavailable storage, rather than permission to overwrite an unknown record", () => {
    vi.mocked(storage.getItem).mockImplementation(() => { throw new Error("denied"); });
    const view = mount();
    act(() => { expect(view.result.current.update(previous => ({ ...previous, status: "deferred", step: 2 }))).toBe(false); });
    expect(view.result.current.state.step).toBe(2); expect(view.result.current.storageError).toBe("read");
    expect(storage.setItem).not.toHaveBeenCalled();
  });

  it("retains unsaved answers after a quota failure and retries a later explicit update", () => {
    const original = seed(A, state({ status: "progress", step: 1 }));
    const view = mount();
    vi.mocked(storage.setItem).mockImplementation(() => { throw new Error("quota"); });
    act(() => { expect(view.result.current.update(previous => ({ ...previous, step: 2, answers: { ...previous.answers, principle: "Keep this edit" } }))).toBe(false); });
    expect(view.result.current.state.answers.principle).toBe("Keep this edit");
    expect(view.result.current.storageError).toBe("save"); expect(view.result.current.persistence).toBe("unavailable");
    expect(values.get(key(A))).toBe(original);
    view.rerender({ ...initial, runtimeScope: "freshness-A:0:another-workspace", workspace: "Other work" });
    expect(view.result.current.state.answers.principle).toBe("Keep this edit");
    vi.mocked(storage.setItem).mockImplementation((name, value) => { values.set(name, value); });
    act(() => { expect(view.result.current.update(previous => ({ ...previous, step: 3 }))).toBe(true); });
    expect(view.result.current.storageError).toBeNull(); expect(view.result.current.persistence).toBe("account");
    expect(JSON.parse(values.get(key(A))!).state.answers.principle).toBe("Keep this edit");
  });

  it("preserves document versions when a save fails and allows retrying that same version", () => {
    const gift = document();
    const original = seed(A, state({ status: "complete", step: 8, documentId: gift.id, documents: [gift] }));
    const view = mount();
    const revision = { ...document("0.2"), stage: "saved" as const, title: "My edited judgment" };
    const saveRevision = (previous: JourneyPreviewState) => ({ ...previous,
      documents: [revision, ...previous.documents.filter(item => item.version !== revision.version)] });
    vi.mocked(storage.setItem).mockImplementation(() => { throw new Error("quota"); });
    act(() => { expect(view.result.current.update(saveRevision, { preserveOnFailure: true })).toBe(false); });
    expect(view.result.current.state.documents).toEqual([gift]);
    expect(view.result.current.storageError).toBe("save");
    expect(values.get(key(A))).toBe(original);
    vi.mocked(storage.setItem).mockImplementation((name, value) => { values.set(name, value); });
    act(() => { expect(view.result.current.update(saveRevision, { preserveOnFailure: true })).toBe(true); });
    expect(view.result.current.storageError).toBeNull();
    expect(view.result.current.state.documents).toEqual([revision, gift]);
    expect(JSON.parse(values.get(key(A))!).state.documents).toEqual([revision, gift]);
  });

  it.each([WALL_CHANGED, ASSISTANT_CONTEXT_CHANGED])("revokes old handlers immediately on %s, before new props arrive", event => {
    const view = mount();
    act(() => view.result.current.update(previous => ({ ...previous, status: "progress", step: 3 })));
    const stale = view.result.current.update;
    const raw = values.get(key(A));
    act(() => window.dispatchEvent(new Event(event)));
    expect(view.result.current.ready).toBe(false); expect(view.result.current.state.step).toBe(0);
    const mutator = vi.fn((previous: JourneyPreviewState) => ({ ...previous, step: 8 }));
    act(() => { expect(stale(mutator)).toBe(false); }); expect(mutator).not.toHaveBeenCalled(); expect(values.get(key(A))).toBe(raw);
    view.rerender({ ...initial, runtimeScope: "newly-confirmed-context" });
    expect(view.result.current.state.step).toBe(3);
    const afterUnmount = view.result.current.update;
    view.unmount(); act(() => { expect(afterUnmount(mutator)).toBe(false); }); expect(mutator).not.toHaveBeenCalled();
  });

  it("does not let a mutating or invalid updater corrupt the live snapshot or persisted content", () => {
    const view = mount();
    act(() => view.result.current.update(previous => ({ ...previous, status: "progress", answers: { ...previous.answers, principle: "Original" } })));
    const raw = values.get(key(A));
    act(() => { expect(view.result.current.update(previous => { previous.answers.principle = "Should not escape"; previous.step = -1; return previous; })).toBe(false); });
    expect(view.result.current.state.answers.principle).toBe("Original"); expect(values.get(key(A))).toBe(raw);
    expect(view.result.current.storageError).toBe("save");
    view.result.current.state.answers.principle = "Mutating a returned value";
    view.rerender({ ...initial });
    expect(view.result.current.state.answers.principle).toBe("Original");
  });

  it("persists only a non-secret personalSave link, never a recovery code", () => {
    const view = mount();
    const gift = document();
    act(() => { expect(view.result.current.update(previous => ({
      ...previous,
      status: "complete",
      step: 8,
      documentId: gift.id,
      documents: [{
        ...gift,
        personalSave: {
          asset_id: "asset:work:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
          version: "1.0.0",
          label: "My first judgment",
          at: "2026-10-20T00:00:00Z",
        },
      }],
    }))).toBe(true); });
    const raw = values.get(key(A))!;
    expect(JSON.parse(raw).state.documents[0].personalSave).toMatchObject({
      asset_id: "asset:work:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      version: "1.0.0",
      label: "My first judgment",
    });
    expect(raw).not.toMatch(/recovery_code|wrapped_key|device_key|salt|kdf_params/i);

    const before = JSON.stringify(view.result.current.state);
    act(() => { expect(view.result.current.update(previous => ({
      ...previous,
      documents: previous.documents.map(item => ({
        ...item,
        personalSave: { ...item.personalSave!, recovery_code: "SECRET" } as never,
      })),
    }))).toBe(false); });
    expect(JSON.stringify(view.result.current.state)).toBe(before);
  });
});
