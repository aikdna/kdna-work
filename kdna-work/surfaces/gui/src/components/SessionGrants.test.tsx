import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "../api";
import { SessionGrants } from "./SessionGrants";
import i18n, { initI18n } from "../i18n";

initI18n();
beforeEach(async () => { await i18n.changeLanguage("en"); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const snapshot = { ok: true, session_id: "a", mode: "interactive", running: false, tools: ["write_file"], commands: ["printf 'hello'  "] };
it("reads a validated session grant snapshot", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(snapshot))));
  expect(await api.getSessionGrants("a")).toEqual(snapshot);
});
it("does not turn HTTP errors or a foreign snapshot into an empty list", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error: "not created", code: "not_found" }), { status: 404 }))
    .mockResolvedValueOnce(new Response(JSON.stringify({ ...snapshot, session_id: "b" })));
  vi.stubGlobal("fetch", fetch);
  await expect(api.getSessionGrants("a")).rejects.toThrow();
  await expect(api.getSessionGrants("a")).rejects.toThrow();
});
it("sends a complete exact command and validates mutation responses", async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...snapshot, commands: [] })));
  vi.stubGlobal("fetch", fetch);
  await api.revokeSessionGrant("a", "command", "printf 'hello'  ");
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ kind: "command", value: "printf 'hello'  " });
});

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }

it.each([
  { ...snapshot, running: "false" }, { ...snapshot, tools: null }, { ...snapshot, commands: [0] },
  { ...snapshot, mode: "unrestricted" }, { ...snapshot, ok: false }, null,
])("rejects malformed snapshots without inventing empty grants (%j)", async (body) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(body)));
  await expect(api.getSessionGrants("a")).rejects.toThrow();
});
it("does not claim revocation if the returned snapshot still has the entry", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(snapshot)));
  // R3: the API layer no longer invents an English sentence for this; the failure is carried by
  // the typed error + its `code`, and the界面 says the product's words.
  const err = await api.revokeSessionGrant("a", "tool", "write_file").catch((e) => e);
  expect(err).toBeInstanceOf(api.SessionGrantsError);
  expect((err as api.SessionGrantsError).code).toBe("invalid_response");
  expect((err as Error).message).toBe("");
});
it.each([null, 0, [], {}, ""])("does not send an invalid exact grant value (%j)", async (value) => {
  const fetch = vi.fn(); vi.stubGlobal("fetch", fetch);
  await expect(api.revokeSessionGrant("a", "command", value as never)).rejects.toThrow();
  expect(fetch).not.toHaveBeenCalled();
});
it("waits for persistence, prevents duplicate mutations and restores keyboard focus", async () => {
  const saving = deferred<Response>();
  const fetch = vi.fn().mockResolvedValueOnce(response(snapshot)).mockReturnValueOnce(saving.promise);
  vi.stubGlobal("fetch", fetch);
  render(<SessionGrants sessionId="a" />);
  const button = await screen.findByRole("button", { name: "Revoke Tools: write_file" });
  button.focus(); fireEvent.click(button); fireEvent.click(button);
  expect(screen.getByText("write_file")).toBeTruthy();
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(fetch).toHaveBeenCalledTimes(2);
  await act(async () => saving.resolve(response({ ...snapshot, tools: [] })));
  await waitFor(() => expect(screen.queryByText("write_file")).toBeNull());
  expect(document.activeElement?.textContent).toContain("Remembered entry removed");
});
it("preserves failed entries and provides refresh recovery", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(snapshot))
    .mockResolvedValueOnce(response({ ok: false, error: "disk failed", code: "save_failed" }, 500))
    .mockResolvedValueOnce(response({ ...snapshot, tools: [] }));
  vi.stubGlobal("fetch", fetch); render(<SessionGrants sessionId="a" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revoke Tools: write_file" }));
  await screen.findByRole("alert");
  expect(screen.getByText("write_file")).toBeTruthy();
  expect(document.activeElement).toBe(screen.getByRole("alert"));
  fireEvent.click(screen.getByRole("button", { name: "Refresh approvals" }));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(screen.queryByText("write_file")).toBeNull();
});
it("does not let a stale GET overwrite the confirmed POST", async () => {
  const stale = deferred<Response>();
  const fetch = vi.fn().mockResolvedValueOnce(response(snapshot)).mockReturnValueOnce(stale.promise)
    .mockResolvedValueOnce(response({ ...snapshot, tools: [] }));
  vi.stubGlobal("fetch", fetch); render(<SessionGrants sessionId="a" />);
  await screen.findByText("write_file");
  fireEvent(window, new Event("focus"));
  fireEvent.click(screen.getByRole("button", { name: "Revoke Tools: write_file" }));
  await waitFor(() => expect(screen.queryByText("write_file")).toBeNull());
  await act(async () => stale.resolve(response(snapshot)));
  expect(screen.queryByText("write_file")).toBeNull();
});
it("settles an in-flight revocation when the interface language changes", async () => {
  const post = deferred<Response>();
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(response(snapshot)).mockReturnValueOnce(post.promise));
  render(<SessionGrants sessionId="a" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revoke Tools: write_file" }));
  await act(async () => { await i18n.changeLanguage("zh"); });
  await act(async () => post.resolve(response({ ...snapshot, tools: [] })));
  await waitFor(() => expect(screen.queryByText("write_file")).toBeNull());
  expect((screen.getByRole("button", { name: "刷新授权" }) as HTMLButtonElement).disabled).toBe(false);
  expect(screen.getByText("已删除此条授权记忆，其他审批规则仍然适用。")).toBeTruthy();
});
it("cannot apply an old session mutation to the newly selected session", async () => {
  const post = deferred<Response>();
  const fetch = vi.fn().mockResolvedValueOnce(response(snapshot)).mockReturnValueOnce(post.promise)
    .mockResolvedValueOnce(response({ ...snapshot, session_id: "b", tools: ["session-b-tool"] }));
  vi.stubGlobal("fetch", fetch);
  const view = render(<SessionGrants sessionId="a" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revoke Tools: write_file" }));
  view.rerender(<SessionGrants sessionId="b" />);
  await screen.findByText("session-b-tool");
  await act(async () => post.resolve(response({ ...snapshot, tools: [] })));
  expect(screen.getByText("session-b-tool")).toBeTruthy();
  expect(screen.queryByText(/Remembered entry removed/)).toBeNull();
  view.unmount(); fireEvent(window, new Event("focus"));
  expect(fetch).toHaveBeenCalledTimes(3);
});
it("discards old session GET and POST responses on switch or unmount", async () => {
  const stale = deferred<Response>();
  const fetch = vi.fn().mockReturnValueOnce(stale.promise).mockResolvedValueOnce(response({ ...snapshot, session_id: "b", tools: ["new-tool"] }));
  vi.stubGlobal("fetch", fetch);
  const view = render(<SessionGrants sessionId="a" />);
  view.rerender(<SessionGrants sessionId="b" />);
  await screen.findByText("new-tool");
  await act(async () => stale.resolve(response(snapshot)));
  expect(screen.queryByText("write_file")).toBeNull();
  const post = deferred<Response>(); fetch.mockReturnValueOnce(post.promise);
  fireEvent.click(screen.getByRole("button", { name: "Revoke Tools: new-tool" }));
  view.unmount(); await act(async () => post.resolve(response({ ...snapshot, session_id: "b", tools: [] })));
  expect(screen.queryByTestId("session-grants")).toBeNull();
});
it("distinguishes an unknown session from an empty list and can refresh", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response({ ok: false, error: "unknown", code: "not_found" }, 404))
    .mockResolvedValueOnce(response({ ...snapshot, tools: [], commands: [] }));
  vi.stubGlobal("fetch", fetch); render(<SessionGrants sessionId="a" />);
  await screen.findByText(/approvals are unknown/);
  expect(screen.queryByText("No remembered entries in this group.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Refresh approvals" }));
  await waitFor(() => expect(screen.getAllByText("No remembered entries in this group.")).toHaveLength(2));
});
it("disables revoke during active/recovery work, but permits refresh", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...snapshot, running: true })));
  render(<SessionGrants sessionId="a" />);
  const button = await screen.findByRole("button", { name: "Revoke Tools: write_file" });
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/awaiting recovery/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Refresh approvals" }) as HTMLButtonElement).disabled).toBe(false);
});
it("paginates without hiding the total or truncating exact commands", async () => {
  const commands = Array.from({ length: 12 }, (_, i) => `printf 'long-${i}-${"x".repeat(300)}'  `);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...snapshot, commands })));
  render(<SessionGrants sessionId="a" />);
  await screen.findByText("1–10 of 12");
  expect(document.querySelectorAll("code")[1].textContent).toBe(commands[0]);
  fireEvent.click(screen.getByRole("button", { name: "Next Exact commands" }));
  expect(screen.getByText("11–12 of 12")).toBeTruthy();
  expect(document.querySelectorAll("code")[2].textContent).toBe(commands[11]);
});
it("a failed load with no server message speaks the product's words, never our English fallback", async () => {
  // R3 语言一致（读于 1a97b761）：`api.ts` 的客户端兜底句原先直接把英文摆到人眼前
  // （`Could not load session grants.`），而 i18n 门只扫 .tsx，`.ts` 里的这句从未被查过。
  // 现在客户端不再发明句子：没有服务器消息时由界面用 `sessionGrants.failed` 说产品的话。
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ok: false, code: "invalid_response" }, 500)));
  render(<SessionGrants sessionId="a" />);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain(i18n.t("sessionGrants.failed"));
  expect(document.body.textContent).not.toContain("Could not load session grants.");
});
