import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import { AssistantNameForm, AssistantPreferences, SuperAssistantNaming, SuperAssistantView } from "./SuperAssistantView";

initI18n();
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const identity = { id: "sa-" + "a".repeat(32), name: "小知", created_at: 1, updated_at: 1 };
const props = { phoneRequests: { records: [], draft:"", draftRevision:0, setDraft:vi.fn(), prepareDraft:vi.fn(), send: vi.fn(), query: vi.fn(), release: vi.fn() }, snapshot: { ok: true as const, authenticated: true, identity }, loading: false, error: false,
  onRetry: vi.fn(), onSave: vi.fn().mockResolvedValue(identity), onNewConversation: vi.fn() };

it("requires an explicit nonempty name and shows a save failure without leaving setup", async () => {
  const save = vi.fn().mockRejectedValue(new Error("offline")); const done = vi.fn();
  render(<SuperAssistantNaming onSave={save} onDone={done} />);
  const confirm = screen.getByRole("button", { name: "确认名字" }) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("助手的名字"), { target: { value: "小知" } });
  fireEvent.click(confirm);
  await screen.findByRole("alert");
  expect(done).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: /跳过/ })).toBeNull();
});

it("renames the same identity rather than creating another", async () => {
  const save = vi.fn().mockResolvedValue({ ...identity, name: "知知" });
  render(<AssistantNameForm identity={identity} onSave={save} />);
  fireEvent.change(screen.getByLabelText("助手的名字"), { target: { value: "知知" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith("知知", identity.id));
});

it("shows real identity with live Memory, Soul KDNA, and Domain status instead of pending placeholders", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("/v1/memory/personal")) return { ok: true, json: async () => ({ memory: [{ subject: "style", statement: "concise" }] }) };
    if (u.includes("/v1/library/assets")) return { ok: true, json: async () => ({ ok: true, assets: [{ asset_id: "kdna:domain:review", version: "1.0.0", title: "Review", state: "enabled" }] }) };
    if (u.includes("/v1/library/personal/assets")) return { ok: true, json: async () => ({ ok: true, assets: [{ asset_id: "kdna:personal:soul", version: "1.0.0", title: "Soul", soul: true, state: "enabled" }] }) };
    return { ok: true, json: async () => ({}) };
  }));
  render(<SuperAssistantView {...props} />);
  expect(screen.getByRole("heading", { name: "小知" })).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "身份与权限" }));
  await waitFor(() => expect(screen.getByTestId("super-assistant-identity-context")).toBeTruthy());
  expect(screen.queryByText("专属 KDNA 尚未接入")).toBeNull();
  expect(screen.queryByText("独立记忆尚未接入")).toBeNull();
  expect(screen.getByTestId("super-assistant-identity-context").textContent).toContain("1");
});

it("does not show another identity when authentication is unavailable", () => {
  render(<SuperAssistantView {...props} snapshot={{ ok: true, authenticated: false, identity: null }} />);
  expect(screen.queryByText("小知")).toBeNull();
  expect(screen.getByText("登录后设置你的超级助手")).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
});

it("opens the real dedicated conversation path and renders only server history", async () => {
  const start = vi.fn(), resume = vi.fn();
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("/v1/memory/personal")) return { ok: true, json: async () => ({ memory: [] }) };
    if (u.includes("/v1/library/assets") || u.includes("/v1/library/personal/assets")) return { ok: true, json: async () => ({ ok: true, assets: [] }) };
    return { ok: true, json: async () => ({ sessions: [{ session_id: "real-thread", workspace: "/synthetic", agent: "cowork", title: "真实保存的任务", assistant_id: identity.id }] }) };
  }));
  render(<SuperAssistantView {...props} snapshot={{ ...props.snapshot, capabilities: { conversation: true, memory: true, judgment: true, learning: false } }}
    onStartAssistant={start} onResumeAssistant={resume} />);
  fireEvent.click(screen.getByRole("button", { name: "开始专属对话" }));
  expect(start).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "历史" }));
  fireEvent.click(await screen.findByRole("button", { name: "真实保存的任务" }));
  expect(resume).toHaveBeenCalledWith("real-thread", "/synthetic", "cowork");
  fireEvent.click(screen.getByRole("button", { name: "身份与权限" }));
  expect(await screen.findByTestId("super-assistant-identity-context")).toBeTruthy();
  expect(screen.queryByText("专属 KDNA 尚未接入")).toBeNull();
  vi.unstubAllGlobals();
});

it("shows stored UTC history times in local time and omits invalid timestamps", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ sessions: [
    { session_id: "utc-thread", workspace: "/synthetic", agent: "cowork", title: "UTC history", updated_at: "2026-09-29 01:00:00", assistant_id: identity.id },
    { session_id: "invalid-thread", workspace: "/synthetic", agent: "cowork", title: "Invalid history", updated_at: "invalid", assistant_id: identity.id },
  ] }) })));
  render(<SuperAssistantView {...props} initialTab="history" snapshot={{ ...props.snapshot, capabilities: { conversation: true, memory: false, judgment: false, learning: false } }} />);
  const utc = await screen.findByRole("button", { name: /UTC history/ });
  expect(utc.querySelector("time")?.textContent).toBe(new Date(Date.UTC(2026, 8, 29, 1)).toLocaleString());
  expect(screen.getByRole("button", { name: "Invalid history" }).querySelector("time")?.textContent).toBe("");
});

it("hides phone tab and AssistantPhoneContact in default OSS developer_only, and shows them when companion edge enables the phone tab", () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, devices: [], assets: [], memory: [] }) })));
  const { rerender } = render(<SuperAssistantView {...props} initialTab="phone" />);
  // Default developer_only hides the phone tab and falls back cleanly from initialTab="phone".
  expect(screen.queryByRole("button", { name: "手机联系" })).toBeNull();
  expect(screen.queryByRole("button", { name: "刷新手机列表" })).toBeNull();

  // Ready companion edge with show_assistant_phone_tab: true surfaces the phone tab.
  rerender(
    <SuperAssistantView
      {...props}
      initialTab="phone"
      companionEdge={{
        state: "ready",
        show_sidebar_entry: true,
        show_assistant_phone_tab: true,
        edge_mode: "sealed",
        notice: null,
      }}
    />,
  );
  expect(screen.getByRole("button", { name: "手机联系" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "刷新手机列表" })).toBeTruthy();

  cleanup();
  render(
    <AssistantPreferences
      snapshot={props.snapshot}
      onSave={props.onSave}
      phoneRequests={props.phoneRequests}
      configuration={{ state: "configured", model: "synthetic" }}
      onRefreshModel={vi.fn()}
    />,
  );
  expect(screen.queryByText("手机联系")).toBeNull();
});
