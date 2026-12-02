import { afterEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "./i18n";
import { resolveInboxItem, Session } from "./api";

class Socket {
  static OPEN = 1;
  static CONNECTING = 0;
  readyState = 1;
  send = vi.fn();
  close = vi.fn();
}

afterEach(() => vi.unstubAllGlobals());

function setup() {
  vi.stubGlobal("WebSocket", Socket);
  const session = new Session("s1", "", "cowork", { onEvent: vi.fn() });
  const socket = (session as unknown as { ws: Socket }).ws;
  return { session, socket };
}

describe("prompt responses bind the displayed identity", () => {
  for (const kind of ["approval", "question", "directory", "plan"] as const) {
    it(`${kind} sends its exact id and rejects absent, other-kind and other-session identities`, () => {
      const { session, socket } = setup();
      const respond = (identity: any) => {
        if (kind === "approval") session.approve("once", identity);
        if (kind === "question") session.respondQuestion("always", identity);
        if (kind === "directory") session.respondDirectory(true, "/tmp/owned", false, identity);
        if (kind === "plan") session.respondPlan(true, "interactive", undefined, identity);
      };
      for (const identity of [undefined, {}, { prompt_id: "old", prompt_kind: kind, session_id: "s2" },
        { prompt_id: "old", prompt_kind: "notification", session_id: "s1" }]) {
        expect(() => respond(identity)).toThrow();
      }
      expect(socket.send).not.toHaveBeenCalled();
      respond({ prompt_id: "old", prompt_kind: kind, session_id: "s1" });
      expect(JSON.parse(socket.send.mock.calls[0][0])).toMatchObject({ prompt_id: "old" });
      socket.readyState = 3;
      expect(() => respond({ prompt_id: "old", prompt_kind: kind, session_id: "s1" })).toThrow();
      expect(socket.send).toHaveBeenCalledTimes(1);
    });
  }

  it.each([409, 200])("REST resolution does not report a rejection as success (HTTP %s)", async (status) => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: status === 200, status,
      json: async () => ({ ok: false, error: "stale prompt" }) })));
    await expect(resolveInboxItem("old", "allow")).rejects.toThrow("stale prompt");
  });
});

// WF-16/WF-24 (Owner 2026-09-26 口径): the sentence a person reads when a prompt cannot be sent must
// be the product's own. The shape this replaces carried a whole English sentence
// ("Disconnected. Reopen this conversation …") inside the Chinese text; the machine-readable half
// is `code`, which needs no English at all.
describe("the connection-drop sentence is the product's own", () => {
  it("says it in the product's language and carries a machine-readable code", () => {
    initI18n(); // zh is the product's primary voice — pin it, the dictionary is the point here
    const { session, socket } = setup();
    socket.readyState = 3;
    let thrown: any;
    try {
      session.approve("once", { prompt_id: "p", prompt_kind: "approval", session_id: "s1" });
    } catch (error) {
      thrown = error;
    }
    expect(thrown).toBeTruthy();
    const text = String(thrown.message);
    expect(text).not.toContain("Reopen this conversation");
    expect(text).not.toContain("Disconnected.");
    // The family check, not just the two strings we removed: no run of three ASCII words.
    expect(text).not.toMatch(/[A-Za-z]{3,}[^A-Za-z\u4e00-\u9fff]{1,3}[A-Za-z]{3,}[^A-Za-z\u4e00-\u9fff]{1,3}[A-Za-z]{3,}/);
    expect(thrown.code).toBe("chat_disconnected");
  });
});
