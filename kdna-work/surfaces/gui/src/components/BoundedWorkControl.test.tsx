import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "../api";
import i18n, { initI18n } from "../i18n";
import { BoundedWorkControl, ProjectBoundedWorkControl } from "./BoundedWorkControl";
import { ApprovalCard } from "./ApprovalCard";
import { InboxItemCard } from "./InboxItemCard";
import { SessionGrants } from "./SessionGrants";
import type { Item } from "../types";

initI18n();
beforeEach(async () => { await i18n.changeLanguage("en"); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
const sid = "p123456abcdef#writer#conversation";
const offer: api.BoundedWorkOffer = {
  attempt_id: "attempt-1", context_id: "context-1", prompt_id: "prompt-1", project_id: "p123456abcdef", member_id: "writer",
  member_name: "Lin", work_title: "Prepare the budget report", root: "/work/budget", action_classes: ["read", "compute", "write", "check", "small_edit"], ttl_seconds: 1800,
};
const waiting: api.BoundedWorkSnapshot = { ok: true, session_id: sid, available: true, offer, bounded_work: null };
const work: NonNullable<api.BoundedWorkSnapshot["bounded_work"]> = {
  attempt_id: offer.attempt_id, context_id: offer.context_id, active: true, work_title: offer.work_title, member_name: offer.member_name,
  contract: { root: offer.root, project_id: offer.project_id, member_id: offer.member_id, attempt_id: offer.attempt_id, action_classes: offer.action_classes, expires_at: Date.now() / 1000 + 1800 },
};
const active: api.BoundedWorkSnapshot = { ok: true, session_id: sid, available: false, offer: null, bounded_work: work };
const empty: api.BoundedWorkSnapshot = { ok: true, session_id: sid, available: false, offer: null, bounded_work: null };
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }

it.each(["task", "__task__1", "assistant#writer#conversation", "p123456abcdef#writer"]) ("does not query work authorization for a non-project employee session (%s)", (sessionId) => {
  const fetch = vi.fn(); vi.stubGlobal("fetch", fetch);
  render(<BoundedWorkControl sessionId={sessionId} promptId="prompt-1" />);
  expect(screen.queryByTestId("bounded-work-control")).toBeNull(); expect(fetch).not.toHaveBeenCalled();
});
it("validates the live offer and sends only its exact request identity", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(waiting)).mockResolvedValueOnce(response({ ...active, approval_resolved: false }));
  vi.stubGlobal("fetch", fetch);
  expect(await api.getSessionBoundedWork(sid)).toEqual(waiting);
  await api.grantSessionBoundedWork(sid, offer);
  expect(fetch.mock.calls[0][0]).toContain(encodeURIComponent(sid));
  expect(fetch.mock.calls[0][1].cache).toBe("no-store");
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ attempt_id: "attempt-1", context_id: "context-1", prompt_id: "prompt-1" });
});
it.each([
  { ...waiting, session_id: "p123456abcdef#other#conversation" }, { ...waiting, available: false },
  { ...waiting, offer: { ...offer, member_id: "other" } }, { ...waiting, offer: { ...offer, action_classes: ["delete"] } },
  { ...waiting, offer: { ...offer, ttl_seconds: 3600 } }, { ...active, bounded_work: { ...work, active: "true" } },
  { ...active, bounded_work: { ...work, contract: { ...work.contract, expires_at: "soon" } } },
  { ...active, bounded_work: { ...work, contract: { ...work.contract, attempt_id: "other" } } },
  null,
])("rejects malformed or foreign snapshots instead of inventing absent authorization (%j)", async (body) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(body)));
  await expect(api.getSessionBoundedWork(sid)).rejects.toThrow();
});
it.each([
  { ...active, approval_resolved: true, bounded_work: { ...work, attempt_id: "other", contract: { ...work.contract, attempt_id: "other" } } },
  { ...active, approval_resolved: true, bounded_work: { ...work, context_id: "other" } },
  { ...active, approval_resolved: true, bounded_work: { ...work, contract: { ...work.contract, root: "/different" } } },
  { ...active, approval_resolved: true, bounded_work: { ...work, contract: { ...work.contract, action_classes: ["read"] } } },
  { ...active, approval_resolved: "true" }, { ...empty, approval_resolved: true },
])("does not report grant success for a stale or unconfirmed receipt (%j)", async (body) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(body)));
  await expect(api.grantSessionBoundedWork(sid, offer)).rejects.toThrow();
});
it("accepts an immutable matching receipt when the current round has already finished", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...empty, accepted_work: work, approval_resolved: true })));
  expect((await api.grantSessionBoundedWork(sid, offer)).bounded_work).toBeNull();
});
it("requires expanding the work scope and an explicit grant, and keeps separately gated actions pending", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(waiting)).mockResolvedValueOnce(response({ ...active, approval_resolved: false }));
  vi.stubGlobal("fetch", fetch);
  const changed = vi.fn(); window.addEventListener(api.INBOX_CHANGED, changed);
  try {
    render(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
    await screen.findByRole("button", { name: "View this round’s work and scope" });
    expect(screen.queryByRole("button", { name: "Authorize this round within this scope" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "This round’s work authorization" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Refresh work authorization" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "View this round’s work and scope" }));
    expect(screen.getByText(offer.work_title)).toBeTruthy(); expect(screen.getByText("Lin")).toBeTruthy(); expect(screen.getByText(offer.root)).toBeTruthy();
    expect(screen.getByText(/Ends when the work ends/)).toBeTruthy(); expect(screen.getByText(/Scripts, commands that copy files/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Authorize this round within this scope" }));
    await screen.findByText(/This particular action still needs separate approval/);
    expect(changed).toHaveBeenCalledTimes(1); expect(fetch).toHaveBeenCalledTimes(2);
  } finally { window.removeEventListener(api.INBOX_CHANGED, changed); }
});
it("keeps read errors unknown and offers a working retry", async () => {
  const fetch = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(response(waiting)); vi.stubGlobal("fetch", fetch);
  render(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
  await screen.findByRole("alert"); expect(screen.queryByText("This round has no continuous-work authorization.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Refresh work authorization" }));
  await screen.findByRole("button", { name: "View this round’s work and scope" }); expect(screen.queryByRole("alert")).toBeNull();
});
it("does not offer a grant from a different pending prompt or a managed project", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(waiting)).mockResolvedValueOnce(response({ ...empty, reason: "assistant_project_execution_not_enabled" })); vi.stubGlobal("fetch", fetch);
  const view = render(<BoundedWorkControl sessionId={sid} promptId="different" />);
  await screen.findByText(/This request no longer offers/); expect(screen.queryByRole("button", { name: "View this round’s work and scope" })).toBeNull();
  view.rerender(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
  await waitFor(() => expect(screen.queryByTestId("bounded-work-control")).toBeNull());
});
it("leaves an unsupported pending action to its existing one-action confirmation", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...empty, reason: "pending_action_requires_separate_approval" })));
  render(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
  await waitFor(() => expect(screen.queryByTestId("bounded-work-control")).toBeNull());
});
it("blocks duplicate grants and does not apply a late grant after the prompt source changes", async () => {
  const post = deferred<Response>();
  const next = { ...waiting, offer: { ...offer, attempt_id: "attempt-2", context_id: "context-2", prompt_id: "prompt-2" } };
  const fetch = vi.fn().mockResolvedValueOnce(response(waiting)).mockReturnValueOnce(post.promise).mockResolvedValueOnce(response(next)); vi.stubGlobal("fetch", fetch);
  const changed = vi.fn(); window.addEventListener(api.INBOX_CHANGED, changed);
  try {
    const view = render(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
    fireEvent.click(await screen.findByRole("button", { name: "View this round’s work and scope" }));
    const grant = screen.getByRole("button", { name: "Authorize this round within this scope" }); fireEvent.click(grant); fireEvent.click(grant);
    expect(fetch).toHaveBeenCalledTimes(2);
    view.rerender(<BoundedWorkControl sessionId={sid} promptId="prompt-2" />);
    await screen.findByRole("button", { name: "View this round’s work and scope" });
    await act(async () => post.resolve(response({ ...active, approval_resolved: true })));
    expect(screen.queryByText("Authorized for this round")).toBeNull(); expect(changed).not.toHaveBeenCalled();
  } finally { window.removeEventListener(api.INBOX_CHANGED, changed); }
});
it("ignores a late read from a previous employee", async () => {
  const old = deferred<Response>(), sid2 = "p123456abcdef#reviewer#conversation";
  const fetch = vi.fn().mockReturnValueOnce(old.promise).mockResolvedValueOnce(response({ ...empty, session_id: sid2 })); vi.stubGlobal("fetch", fetch);
  const view = render(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
  view.rerender(<BoundedWorkControl sessionId={sid2} promptId="prompt-2" />);
  await screen.findByText(/This request no longer offers/);
  await act(async () => old.resolve(response(waiting)));
  expect(screen.queryByRole("button", { name: "View this round’s work and scope" })).toBeNull(); expect(screen.queryByText("Lin")).toBeNull();
});
it("confirms stop and revoke, retains a failed attempt, and waits for the real receipt", async () => {
  const post = deferred<Response>();
  const fetch = vi.fn().mockResolvedValueOnce(response(active)).mockResolvedValueOnce(response({ ok: false, code: "unavailable" }, 409)).mockReturnValueOnce(post.promise); vi.stubGlobal("fetch", fetch);
  render(<BoundedWorkControl sessionId={sid} />);
  fireEvent.click(await screen.findByRole("button", { name: "Stop this work and revoke" }));
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Confirm stop and revoke" }));
  await screen.findByRole("alert"); expect(screen.getByText(/Previous record; current state is unconfirmed.*Authorized for this round/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Confirm stop and revoke" }));
  expect(screen.queryByText(/has been revoked/)).toBeNull();
  await act(async () => post.resolve(response(empty)));
  await screen.findByText(/This work has stopped/);
  expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual({ attempt_id: "attempt-1" });
});
it("rejects revocation receipts that still grant or belong to a different attempt", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(active)).mockResolvedValueOnce(response({ ...active, bounded_work: { ...work, active: false, context_id: "other" } })); vi.stubGlobal("fetch", fetch);
  await expect(api.revokeSessionBoundedWork(sid, "attempt-1", "context-1")).rejects.toThrow();
  await expect(api.revokeSessionBoundedWork(sid, "attempt-1", "context-1")).rejects.toThrow();
});
it("shows an accepted finished round without inventing active authorization", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(waiting)).mockResolvedValueOnce(response({ ...empty, accepted_work: work, approval_resolved: true })); vi.stubGlobal("fetch", fetch);
  render(<BoundedWorkControl sessionId={sid} promptId="prompt-1" />);
  fireEvent.click(await screen.findByRole("button", { name: "View this round’s work and scope" }));
  fireEvent.click(screen.getByRole("button", { name: "Authorize this round within this scope" }));
  await screen.findByText(/no authorization is currently active for this round/); expect(screen.queryByText("Authorized for this round")).toBeNull();
});
it("validates project rows and shows unknown, retry and a live revocation control", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response({ ok: true, project_id: offer.project_id, rows: [{ ...active, session_id: "p000000000000#writer#conversation" }] }))
    .mockResolvedValueOnce(response({ ok: true, project_id: offer.project_id, rows: [active] })); vi.stubGlobal("fetch", fetch);
  render(<ProjectBoundedWorkControl projectId={offer.project_id} />);
  await screen.findByRole("alert"); expect(screen.queryByText(/There are no current work/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Refresh work authorization" }));
  await screen.findByText(offer.work_title); expect(screen.getByRole("button", { name: "Stop this work and revoke" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Authorize this round within this scope" })).toBeNull(); expect(fetch).toHaveBeenCalledTimes(2);
});
it("mounts the current live offer on compact file-write approvals without changing the decision API", async () => {
  const fetch = vi.fn().mockResolvedValue(response(waiting)); vi.stubGlobal("fetch", fetch);
  const onApprove = vi.fn();
  const item: Extract<Item, { kind: "approval" }> = { kind: "approval", name: "write_file", reason: "Please confirm", args: { path: "/work/budget/report.txt", content: "report" }, prompt: { session_id: sid, prompt_id: "prompt-1", prompt_kind: "approval" } };
  render(<ApprovalCard item={item} onApprove={onApprove} compact />);
  await screen.findByRole("button", { name: "View this round’s work and scope" });
  expect(onApprove).not.toHaveBeenCalled(); expect(screen.getByTestId("approval-row")).toBeTruthy();
});
it("uses an inbox item’s actual prompt identity and does not mount controls on read-only cards", async () => {
  const fetch = vi.fn().mockResolvedValue(response(waiting)); vi.stubGlobal("fetch", fetch);
  const item: api.InboxItem = { id: "prompt-1", session_id: sid, kind: "approval", state: "pending", title: "Write report", body: "", resolution: null, inbox: "default", created_at: "", resolved_at: null, data: { tool: "write_file", arguments: { path: "/work/budget/report.txt", content: "report" } } };
  const view = render(<InboxItemCard item={item} onResolve={() => {}} readOnly />);
  expect(fetch).not.toHaveBeenCalled(); expect(screen.queryByTestId("bounded-work-control")).toBeNull();
  view.rerender(<InboxItemCard item={item} onResolve={() => {}} />);
  await screen.findByRole("button", { name: "View this round’s work and scope" });
});
it("does not keep an expired contract displayed as active and retains revocation", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...active, bounded_work: { ...work, contract: { ...work.contract, expires_at: Date.now() / 1000 - 1 } } })));
  render(<BoundedWorkControl sessionId={sid} />);
  await screen.findByText("This authorization is no longer active"); expect(screen.queryByText("Authorized for this round")).toBeNull();
  expect(screen.getByRole("button", { name: "Stop this work and revoke" })).toBeTruthy();
});
it("shows current work beside remembered session approvals, with no new grant from the permissions view", async () => {
  const fetch = vi.fn().mockImplementation((url: string) => Promise.resolve(response(url.endsWith("/bounded-work") ? active : { ok: true, session_id: sid, mode: "interactive", running: true, tools: [], commands: [] }))); vi.stubGlobal("fetch", fetch);
  render(<SessionGrants sessionId={sid} />);
  await screen.findByText(offer.work_title); expect(screen.getByRole("button", { name: "Stop this work and revoke" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Authorize this round within this scope" })).toBeNull(); expect(screen.getByTestId("session-grants")).toBeTruthy();
});
it("marks retained session authorization as an unconfirmed previous record after refresh fails", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(active)).mockRejectedValueOnce(new Error("offline")); vi.stubGlobal("fetch", fetch);
  render(<BoundedWorkControl sessionId={sid} />);
  await screen.findByText(offer.work_title); fireEvent.click(screen.getByRole("button", { name: "Refresh work authorization" }));
  await screen.findByRole("alert"); expect(screen.getByText(/Previous record; current state is unconfirmed/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Stop this work and revoke" }).hasAttribute("disabled")).toBe(false);
});
it("marks retained project rows as unconfirmed and keeps a safe revoke entrance after project refresh fails", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response({ ok: true, project_id: offer.project_id, rows: [active] })).mockRejectedValueOnce(new Error("offline")); vi.stubGlobal("fetch", fetch);
  render(<ProjectBoundedWorkControl projectId={offer.project_id} />);
  await screen.findByText(offer.work_title);
  fireEvent.click(screen.getAllByRole("button", { name: "Refresh work authorization" })[0]);
  await screen.findByText(/Previous record; current state is unconfirmed/);
  expect(screen.getByRole("button", { name: "Stop this work and revoke" }).hasAttribute("disabled")).toBe(false);
});
it("does not describe a retained empty snapshot as current absence after refresh fails", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(empty)).mockRejectedValueOnce(new Error("offline")); vi.stubGlobal("fetch", fetch);
  render(<BoundedWorkControl sessionId={sid} />);
  await screen.findByText("This round has no continuous-work authorization.");
  fireEvent.click(screen.getByRole("button", { name: "Refresh work authorization" }));
  await screen.findByRole("alert"); expect(screen.queryByText("This round has no continuous-work authorization.")).toBeNull();
});

// A20: a live ordinary followup keeps its host-isolated source/work roots. The
// unsupported cleanup has an ordinary deny path, not a stale work-grant offer.
it("keeps a current isolated followup cleanup actionable without a false stale-work warning", async () => {
  const followupSid = "p123456abcdef#writer#t-followup-cleanup#123456abcdef";
  const fetch = vi.fn().mockResolvedValue(response({ ...empty, session_id: followupSid, reason: "pending_action_requires_separate_approval" }));
  vi.stubGlobal("fetch", fetch);
  const onApprove = vi.fn();
  const item: Extract<Item, { kind: "approval" }> = {
    kind: "approval", name: "run_shell", reason: "project deletion requires confirmation",
    args: { command: "rm -rf work/__pycache__" },
    prompt: { session_id: followupSid, prompt_id: "cleanup-prompt", prompt_kind: "approval" },
  };
  render(<ApprovalCard item={item} onApprove={onApprove} compact />);
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.queryByTestId("bounded-work-control")).toBeNull());
  expect(fetch.mock.calls[0][0]).toContain(encodeURIComponent(followupSid));
  expect(fetch.mock.calls[0][1].method || "GET").toBe("GET");
  expect(screen.queryByText(/This request no longer offers/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Authorize this round within this scope" })).toBeNull();
  expect(onApprove).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Deny" }));
  expect(onApprove).toHaveBeenCalledTimes(1);
  expect(onApprove).toHaveBeenCalledWith("deny");
  expect(fetch).toHaveBeenCalledTimes(1);
});
it("retains an unknown-work warning for an unverified root instead of hiding it as separate approval", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...empty, reason: "project_workspace_mismatch" })));
  render(<BoundedWorkControl sessionId={sid} promptId="cleanup-prompt" />);
  await screen.findByText(/This request no longer offers/);
  expect(screen.getByRole("button", { name: "Refresh work authorization" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Authorize this round within this scope" })).toBeNull();
});
it("never queries or revives a resolved historical followup cleanup card", () => {
  const fetch = vi.fn(); vi.stubGlobal("fetch", fetch);
  const item: api.InboxItem = {
    id: "cleanup-prompt", session_id: "p123456abcdef#writer#t-followup-cleanup#123456abcdef",
    kind: "approval", state: "resolved", title: "Clear cache", body: "", resolution: "deny",
    inbox: "default", created_at: "", resolved_at: "",
    data: { tool: "run_shell", arguments: { command: "rm -rf work/__pycache__" } },
  };
  render(<InboxItemCard item={item} onResolve={vi.fn()} />);
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByTestId("bounded-work-control")).toBeNull();
  expect(screen.queryByRole("button", { name: "Deny" })).toBeNull();
});
