import { beforeEach, describe, expect, it } from "vitest";
import { setComposerTextDraftOwner, WorkTextDraft } from "./composerTextDraft";

const owner = "verified-subject";
const slot = ["session", "cowork", "/synthetic/workspace", "conversation"];
let marker: string;

function openDraft(allowed = () => true) {
  const draft = new WorkTextDraft();
  draft.bind(owner, marker, slot, allowed);
  return draft;
}

beforeEach(() => {
  localStorage.clear();
  marker = setComposerTextDraftOwner(owner)!;
});

describe("persistent Work text draft slots", () => {
  it("keeps a newer window's text when an older submission is acknowledged", () => {
    const older = openDraft();
    older.current = { text: "Earlier text", attachments: [] };
    older.sent("conversation", "earlier-request", "Earlier text");

    const newer = openDraft();
    newer.current = { text: "Later text", attachments: [] };
    older.observeReceipts("conversation", new Set(["earlier-request"]), true);
    older.current = { text: "", attachments: [] };

    expect(openDraft().current.text).toBe("Later text");
  });

  it("blocks a stale window's writes even when the same person signs back in elsewhere", () => {
    const earlierWindow = openDraft();
    earlierWindow.current = { text: "Before sign-out", attachments: [] };
    setComposerTextDraftOwner();
    marker = setComposerTextDraftOwner(owner)!;
    earlierWindow.current = { text: "A late local callback", attachments: [] };
    expect(openDraft().current.text).toBe("");
  });
});
