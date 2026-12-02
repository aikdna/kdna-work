import { beforeEach, describe, expect, it } from "vitest";

import { readAbandonOutbox, writeAbandonOutbox } from "./App";
import { en } from "./locales/en";
import { zh } from "./locales/zh";

// WF-47 — the two judgements on the card `send-while-pending`:
//  (a) a message confirmed while something was waiting must still arrive, or be said not to have
//      arrived: the queue survives a reload (V2′ run `20260925T150240Z-66e1fb00` — the confirmation
//      only worked inside one page load, and one probe never reached the session at all);
//  (b) "send anyway" stops the running step, so the confirmation has to say so.
describe("send while something is waiting on you", () => {
  beforeEach(() => { localStorage.clear(); });

  it("keeps the confirmed message outside the component, so a reload cannot drop it silently", () => {
    const queued = { sessionId: "s-1", text: "先按九月的口径来。", attachments: [] };
    writeAbandonOutbox(queued);
    expect(readAbandonOutbox()).toEqual(queued);          // survives a remount/reload
    writeAbandonOutbox(null);
    expect(readAbandonOutbox()).toBeNull();               // cleared once it is really sent
  });

  it("says that sending anyway stops the running step", () => {
    const zhText = zh.composer.abandonPendingConfirm as string;
    const enText = en.composer.abandonPendingConfirm as string;
    expect(zhText).toContain("中断");
    expect(enText).toContain("stops the step");
  });
});
