import { describe, expect, it } from "vitest";

import { composerKey, draftScopeFor } from "./App";

// `return-restores-work` (V′ run `20260925T155752Z-0170eb1b`): a half-typed message in an
// ordinary task was gone after switching away and back. Two mechanisms have to hold for the
// journey to be restorable, and both are pinned here — the slot has to be **per session**, and
// the composer has to be **remounted** on a session switch so it restores that session's slot.
// The old shape (one constant "ordinary-composer" key, no retained draft for ordinary tasks)
// cannot satisfy either assertion.
describe("composer draft slots", () => {
  it("gives every ordinary task its own slot, scoped by owner and workspace", () => {
    const scope = draftScopeFor("", "/w");
    expect(draftScopeFor("", "/other")).not.toBe(scope);
    expect(draftScopeFor("sa-1", "/w")).not.toBe(scope);
  });

  it("keys the composer per session, so a switch remounts it and restores that session's draft", () => {
    const scope = draftScopeFor("", "/w");
    const first = composerKey(false, "", scope, "task-a");
    const second = composerKey(false, "", scope, "task-b");
    expect(first).not.toBe(second);
    expect(composerKey(false, "", scope, "task-a")).toBe(first);
  });

  it("keeps the assistant owner in the key it already had", () => {
    expect(composerKey(true, "sa-1", draftScopeFor("sa-1", "/w"), "s1")).toBe("sa-1:s1");
  });
});
