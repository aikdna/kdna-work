// 阶段 10 (D36): the 派活 surface. What these pin, in the order the work order lists it:
//   * a phone-dispatched task is visible here with its source, its time and its state;
//   * it is operable — 继续 / 接管 / 取消 — and each action hits the right endpoint;
//   * a task that already ended keeps its outcome and shows no live-task controls;
//   * an endpoint that does not answer is an error, never a fake empty list;
//   * the desktop's own compose box writes the same one-sentence payload the phone writes.
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { TasksView } from "./TasksView";
import { initI18n } from "../i18n";
import type { DispatchedTask } from "../api";
import { TASKS_CHANGED, WALL_CHANGED } from "../api";

const i18n = initI18n();

const task = (over: Partial<DispatchedTask> = {}): DispatchedTask => ({
  task_id: "t0123456789ab",
  item_id: "task:t0123456789ab",
  session_id: "__task__t0123456789ab",
  text: "把今天的待办整理成三条",
  state: "running",
  source: "mobile",
  source_label: "单位里的手机",
  device_id: "dev-1",
  device_name: "单位里的手机",
  created_at: new Date().toISOString(),
  started_at: "",
  finished_at: "",
  result: "",
  error: "",
  failure_kind: "",
  attempts: 1,
  handled_by: "",
  handled_at: "",
  answered_by: "",
  answered_via: "",
  session_workspace: "/w",
  session_agent: "cowork",
  ...over,
});

type Call = { url: string; method: string; body: unknown };

function stubFetch(snapshot: unknown, extras: { match: string; method?: string; json: unknown; ok?: boolean }[] = []) {
  const calls: Call[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method || "GET").toUpperCase();
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    for (const extra of extras) {
      if (url.includes(extra.match) && extra.method === method) {
        return { ok: extra.ok ?? true, status: extra.ok === false ? 400 : 200, json: async () => extra.json } as Response;
      }
    }
    return { ok: true, status: 200, json: async () => snapshot } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  if (i18n.language !== "zh") await i18n.changeLanguage("zh");
});

const snapshot = (tasks: DispatchedTask[]) => ({
  ok: true,
  tasks,
  counts: tasks.reduce<Record<string, number>>((acc, t) => {
    acc[t.state] = (acc[t.state] ?? 0) + 1;
    return acc;
  }, {}),
  pending: tasks.filter((t) => t.state !== "answered").map((t) => t.task_id),
  running: [],
});

it("can refresh after an account change without restoring a late response from the old account", async () => {
  let finishOld!: (value: Response) => void;
  const oldRequest = new Promise<Response>(resolve => { finishOld = resolve; });
  const current = task({ task_id: "current", text: "当前账号的任务" });
  const response = (tasks: DispatchedTask[]) => ({ ok: true, status: 200, json: async () => snapshot(tasks) }) as Response;
  vi.stubGlobal("fetch", vi.fn().mockReturnValueOnce(oldRequest).mockResolvedValue(response([current])));
  render(<TasksView onOpenSession={vi.fn()} />);
  fireEvent(window, new Event(WALL_CHANGED));
  expect(screen.getByTestId("tasks-error")).toBeTruthy();
  expect(screen.queryByTestId("tasks-empty")).toBeNull();
  fireEvent.click(screen.getByTestId("tasks-error-retry"));
  await screen.findByText("当前账号的任务");
  await act(async () => { finishOld(response([task({ text: "旧账号任务" })])); });
  expect(screen.queryByText("旧账号任务")).toBeNull();
  expect(screen.getByText("当前账号的任务")).toBeTruthy();
});

it("keeps known task rows while a failed refresh is visible and retryable", async () => {
  const response = { ok: true, status: 200, json: async () => snapshot([task()]) } as Response;
  const fetch = vi.fn().mockResolvedValue(response);
  vi.stubGlobal("fetch", fetch);
  render(<TasksView onOpenSession={vi.fn()} />);
  await screen.findByTestId("task-text-t0123456789ab");
  fetch.mockRejectedValueOnce(new Error("offline"));
  fireEvent(window, new Event(TASKS_CHANGED));
  await screen.findByTestId("tasks-refresh-error");
  expect(screen.getByTestId("task-text-t0123456789ab")).toBeTruthy();
  fireEvent.click(screen.getByTestId("tasks-refresh-error-retry"));
  await waitFor(() => expect(screen.queryByTestId("tasks-refresh-error")).toBeNull());
});

it.each([
  { scenario: "authorizes and revokes one protected phone task", changesAccount: false, canCancel: true, usesPassword: false },
  { scenario: "authorizes the original phone file with its local password", changesAccount: false, canCancel: true, usesPassword: true },
  { scenario: "shows that an authorization already left the pending state", changesAccount: false, canCancel: false, usesPassword: false },
  { scenario: "ignores an authorization response from the previous account", changesAccount: true, canCancel: false, usesPassword: false },
])("$scenario", async ({ changesAccount, canCancel, usesPassword }) => {
  const route = "/v1/tasks/mobile-judgment-authorization";
  const selection = { asset_id: "fixture:phone-judgment", asset_version: "1.0.0", judgment_ids: ["judgment:evidence"] };
  const asset = {
    asset_id: selection.asset_id, version: selection.asset_version, title: "手机导出的判断",
    asset_sha256: "sha256:" + "a".repeat(64), state: "enabled", protected: true,
    protection: usesPassword ? { key_ref: null, has_recovery: false, slots: [{ slot: "primary", index: 0 }] }
      : { key_ref: { account: "fixture" }, has_recovery: true },
  };
  const fixturePassword = " synthetic original password ";
  const target = { target_provider: "gemini", target_model: "gemini-4-hydrogen" };
  const authorization = {
    permit_id: "permit-1", text: "  比对审查证据后保存报告  ".trim(), workspace: "/w",
    device_id: "phone-1", device_name: "演示 iPhone", expires_at: "2026-12-05T00:40:00Z",
    selection, ...target,
  };
  const pending = { ok: true, authorizations: [] as typeof authorization[] };
  const result = { ok: true, authorization };
  let finishPost!: (value: typeof result) => void;
  const postResponse = new Promise<typeof result>(resolve => { finishPost = resolve; });
  const calls = stubFetch({ ...snapshot([]), desktop_workspace: "/w" }, [
    { match: route + "/pending", method: "GET", json: pending },
    { match: route, method: "POST", json: postResponse },
    { match: route + "/permit-1", method: "DELETE", json: { ok: true, cancelled: canCancel } },
    { match: "/v1/devices", method: "GET", json: { devices: [
      { device_id: "phone-1", display_name: "演示 iPhone", state: "active", public_key: "fixture-key" },
      { device_id: "revoked", display_name: "已撤销手机", state: "revoked", public_key: "fixture-key" },
    ] } },
    { match: "/v1/library/assets", method: "GET", json: { ok: true, assets: [asset, { ...asset, asset_id: "public", protected: false }] } },
    { match: "/v1/library/protected-read", method: "POST", json: { ok: true, catalog: [{ judgment_id: "judgment:evidence", focus: "先核对证据" }] } },
    { match: "/v1/tasks/protected-authorization/preview", method: "POST", json: {
      ok: true, ...target, unlock: { device_key_available: !usesPassword, has_recovery: !usesPassword },
    } },
    { match: "/v1/tasks/protected-authorization/verify", method: "POST", json: { ok: true, verified: true } },
  ]);
  render(<TasksView onOpenSession={vi.fn()} allowProtected activeModel="gemini:gemini-4-hydrogen"
    companionEdge={{ state: "ready", edge_mode: "sealed", show_sidebar_entry: true, show_assistant_phone_tab: true }} />);
  await screen.findByTestId("tasks-empty");
  fireEvent.click(screen.getByTestId("tasks-phone-create-open"));
  const phone = await screen.findByTestId("tasks-phone-device");
  expect(screen.queryByText("已撤销手机")).toBeNull();
  expect(screen.getByTestId<HTMLButtonElement>("tasks-create-submit").disabled).toBe(true);
  fireEvent.change(phone, { target: { value: "phone-1" } });
  fireEvent.change(screen.getByTestId("tasks-create-text"), { target: { value: `  ${authorization.text}  ` } });
  fireEvent.click(await screen.findByTestId("tasks-create-asset-fixture:phone-judgment@1.0.0"));
  expect(screen.queryByTestId("tasks-create-asset-public@1.0.0")).toBeNull();
  expect(screen.queryByTestId("tasks-create-mode-none")).toBeNull();
  if (usesPassword) {
    expect(screen.queryByTestId("tasks-create-protected-unlock-device")).toBeNull();
    fireEvent.change(screen.getByTestId("tasks-create-protected-unlock-password-input"), { target: { value: fixturePassword } });
    fireEvent.click(screen.getByTestId("tasks-create-protected-unlock-password"));
  } else {
    fireEvent.click(screen.getByTestId("tasks-create-protected-unlock-device"));
  }
  fireEvent.click(await screen.findByTestId("tasks-create-judgment-judgment:evidence"));
  fireEvent.click(screen.getByTestId("tasks-create-protected-authorize"));
  await screen.findByTestId("protected-auth-target-badge");
  expect(screen.getByTestId(usesPassword ? "protected-auth-method-password" : "protected-auth-method-device")
    .getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
  fireEvent.click(screen.getByTestId("protected-auth-confirm"));
  await screen.findByTestId("tasks-create-protected-authorized-banner");
  fireEvent.click(screen.getByTestId("tasks-create-submit"));
  await waitFor(() => expect(calls.some(call => call.method === "POST" && call.url.endsWith(route))).toBe(true));
  if (changesAccount) {
    fireEvent(window, new Event(WALL_CHANGED));
    await act(async () => { finishPost(result); });
    expect(screen.queryByTestId("tasks-phone-authorization")).toBeNull();
    expect(screen.queryByText(authorization.text)).toBeNull();
    return;
  }
  pending.authorizations = [authorization];
  await act(async () => { finishPost(result); });
  const saved = await screen.findByTestId("tasks-phone-authorization");
  expect(saved.textContent).toContain(authorization.text);
  expect(saved.textContent).toContain("演示 iPhone");
  expect(saved.textContent).not.toContain(fixturePassword);
  const post = calls.find(call => call.method === "POST" && call.url.endsWith(route));
  expect(post?.body).toEqual({
    device_id: "phone-1", text: authorization.text, workspace: "/w", selection,
    protected_authorization: {
      authorized: true, disclosure_acknowledged: true,
      ...(usesPassword ? { unlock_method: "password", password: fixturePassword, slot_index: 0 } : { unlock_method: "device_key" }),
      asset_id: asset.asset_id, asset_sha256: asset.asset_sha256, asset_version: asset.version,
      selected_judgment_ids: selection.judgment_ids, ...target,
    },
  });
  if (usesPassword) {
    const catalog = calls.find(call => call.url.endsWith("/v1/library/protected-read"));
    expect(catalog?.body).toMatchObject({ password: fixturePassword, slot_index: 0 });
  }
  expect(calls.some(call => call.method === "POST" && call.url.endsWith("/v1/tasks"))).toBe(false);
  pending.authorizations = [];
  fireEvent.click(screen.getByRole("button", { name: "撤销授权" }));
  await waitFor(() => expect(screen.queryByTestId("tasks-phone-authorization")).toBeNull());
  expect(calls.some(call => call.method === "DELETE" && call.url.endsWith(route + "/permit-1"))).toBe(true);
  if (!canCancel) expect(screen.getByTestId("tasks-created-note").textContent).toBe("这条授权已结束等待。");
});

describe("the dispatched-task surface", () => {
  it("shows a phone task with its source, its state and its time", async () => {
    stubFetch(snapshot([task()]));
    render(<TasksView onOpenSession={vi.fn()} />);
    const source = await screen.findByTestId("task-source-t0123456789ab");
    expect(source.textContent).toContain("单位里的手机");
    expect(source.getAttribute("data-task-source")).toBe("mobile");
    expect(screen.getByTestId("task-state-t0123456789ab").textContent).toBe("进行中");
    // 时间：the row carries the exact stamp in `title` and a relative word on screen.
    const time = screen.getByTestId("task-time-t0123456789ab");
    expect(time.getAttribute("title")).toBeTruthy();
    expect(time.textContent).toBeTruthy();
    expect(screen.getByTestId("task-text-t0123456789ab").textContent).toBe("把今天的待办整理成三条");
  });

  it("says which entrance a task came through, without inventing a platform", async () => {
    stubFetch(snapshot([task({ source: "desktop", source_label: "", device_id: "" })]));
    render(<TasksView onOpenSession={vi.fn()} />);
    const source = await screen.findByTestId("task-source-t0123456789ab");
    expect(source.textContent).toBe("本机");
    expect(source.getAttribute("data-task-source")).toBe("desktop");
  });

  it("offers 继续 for the task's own thread and hands the task back to the app", async () => {
    stubFetch(snapshot([task()]));
    const onOpenSession = vi.fn();
    render(<TasksView onOpenSession={onOpenSession} />);
    fireEvent.click(await screen.findByTestId("task-open-t0123456789ab"));
    expect(onOpenSession).toHaveBeenCalledTimes(1);
    expect(onOpenSession.mock.calls[0][0].session_id).toBe("__task__t0123456789ab");
    // The workspace/agent ride the row, so opening a task thread needs no second lookup.
    expect(onOpenSession.mock.calls[0][0].session_workspace).toBe("/w");
  });

  it("will not pretend a thread exists when the run never got one", async () => {
    stubFetch(snapshot([task({ state: "failed", session_id: "", failure_kind: "no_workspace" })]));
    render(<TasksView onOpenSession={vi.fn()} />);
    const open = (await screen.findByTestId("task-open-t0123456789ab")) as HTMLButtonElement;
    expect(open.disabled).toBe(true);
    expect(open.getAttribute("title")).toContain("工作目录");
  });

  it("takes a live task over through the endpoint and re-reads the list", async () => {
    const calls = stubFetch(snapshot([task()]), [
      {
        match: "/takeover",
        method: "POST",
        json: { ok: true, changed: true, stopped: true, task: task({ state: "taken_over" }) },
      },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-takeover-t0123456789ab"));
    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && c.url.includes("/takeover"))).toBe(true),
    );
    // ...and the list is re-read afterwards, so the row shows what the home recorded.
    await waitFor(() => expect(calls.filter((c) => c.method === "GET").length).toBeGreaterThan(1));
  });

  it("cancels through the endpoint and says so when the call itself fails", async () => {
    const calls = stubFetch(snapshot([task()]), [
      { match: "/cancel", method: "POST", ok: false, json: { ok: false, code: "unknown_item", error: "任务不存在" } },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-cancel-t0123456789ab"));
    const err = await screen.findByTestId("task-action-error-t0123456789ab");
    expect(err.textContent).toContain("unknown_item");
    expect(calls.some((c) => c.url.includes("/cancel"))).toBe(true);
  });

  it("hides 接管/取消 once the task has an outcome and keeps that outcome", async () => {
    stubFetch(snapshot([task({ state: "answered", result: "三条待办已经列好" })]));
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("task-row-t0123456789ab");
    expect(screen.queryByTestId("task-takeover-t0123456789ab")).toBeNull();
    expect(screen.queryByTestId("task-cancel-t0123456789ab")).toBeNull();
    expect(screen.getByTestId("task-state-t0123456789ab").textContent).toBe("已完成");
    expect(screen.getByTestId("task-result-t0123456789ab").textContent).toContain("三条待办已经列好");
  });

  it("shows a takeover as a takeover, not as a result", async () => {
    stubFetch(
      snapshot([
        task({ state: "taken_over", handled_by: "desktop", finished_at: new Date().toISOString() }),
      ]),
    );
    render(<TasksView onOpenSession={vi.fn()} />);
    expect((await screen.findByTestId("task-state-t0123456789ab")).textContent).toBe("已被接管");
    expect(screen.queryByTestId("task-result-t0123456789ab")).toBeNull();
  });

  it("reports an endpoint that does not answer as an error, never as an empty list", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 500, json: async () => ({}) }) as Response));
    render(<TasksView onOpenSession={vi.fn()} />);
    expect(await screen.findByTestId("tasks-error")).toBeTruthy();
    expect(screen.queryByTestId("tasks-empty")).toBeNull();
  });

  it("says it has nothing only when the endpoint really said nothing", async () => {
    stubFetch(snapshot([]));
    render(<TasksView onOpenSession={vi.fn()} />);
    expect(await screen.findByTestId("tasks-empty")).toBeTruthy();
    expect(screen.queryByTestId("tasks-error")).toBeNull();
  });
});

describe("remote work hub", () => {
  const assets = {
    match: "/v1/library/assets", method: "GET",
    json: { ok: true, assets: [{
      asset_id: "asset:work:a", version: "1.0.0", title: "判断测试", summary: "",
      domain: "", language: "zh", keywords: [], state: "enabled", source: "work-authoring",
    }] },
  };
  const catalog = {
    match: "/v1/library/native-read", method: "POST",
    json: { ok: true, channel: "read_envelope", status: "catalog_only", catalog: [
      { judgment_id: "opening", focus: "先做什么？" },
      { judgment_id: "structure", focus: "如何组织正文？" },
      { judgment_id: "examples", focus: "什么时候给例子？" },
    ] },
  };
  const postTask = { match: "/v1/tasks", method: "POST", json: { ok: true, created: true, task: task() } };

  it("stays history-first: no creation panel, textbox or dispatch until the explicit entry is used", async () => {
    const calls = stubFetch(snapshot([])); const channels = vi.fn();
    render(<TasksView onOpenSession={vi.fn()} onOpenChannels={channels} />);
    await screen.findByTestId("tasks-empty");
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByTestId("tasks-create-panel")).toBeNull();
    expect(screen.queryByTestId("tasks-input")).toBeNull();
    expect(screen.queryByTestId("tasks-send")).toBeNull();
    fireEvent.click(screen.getByTestId("remote-channels"));
    expect(channels).toHaveBeenCalledOnce();
    expect(calls.filter(c => c.method === "POST")).toHaveLength(0);
  });

  it("keeps the first-task draft and exact judgment while choosing a folder, and sends it once", async () => {
    const calls = stubFetch({ ...snapshot([]), desktop_workspace: null }, [
      assets, catalog, postTask,
      { match: "/v1/workspaces/pick", method: "POST", json: { ok: true, path: "/chosen/task-folder" } },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.change(screen.getByTestId("tasks-create-text"), { target: { value: "用判断整理活动安排" } });
    fireEvent.click(screen.getByTestId("tasks-create-mode-selected"));
    fireEvent.click(await screen.findByTestId("tasks-create-asset-asset:work:a@1.0.0"));
    fireEvent.click(await screen.findByTestId("tasks-create-judgment-opening"));
    const submit = screen.getByTestId<HTMLButtonElement>("tasks-create-submit");
    expect(submit.disabled).toBe(true);
    const choose = screen.getByTestId("tasks-create-workspace");
    fireEvent.click(choose);
    fireEvent.click(screen.getByTestId("task-workspace-cancel"));
    expect(screen.getByTestId<HTMLTextAreaElement>("tasks-create-text").value).toBe("用判断整理活动安排");
    expect(screen.getByTestId<HTMLInputElement>("tasks-create-judgment-opening").checked).toBe(true);
    expect(calls.filter(c => c.method === "POST" && c.url.endsWith("/v1/tasks"))).toHaveLength(0);

    fireEvent.click(choose);
    fireEvent.click(screen.getByTestId("task-workspace-browse"));
    await screen.findByText("/chosen/task-folder");
    expect(calls.filter(c => c.method === "POST" && c.url.endsWith("/v1/tasks"))).toHaveLength(0);
    fireEvent.click(submit);
    fireEvent.click(submit);
    await screen.findByTestId("tasks-created-note");
    expect(calls.filter(c => c.method === "POST" && c.url.endsWith("/v1/tasks")).map(c => c.body)).toEqual([{
      text: "用判断整理活动安排",
      selection: { asset_id: "asset:work:a", asset_version: "1.0.0", judgment_ids: ["opening"] },
      workspace: "/chosen/task-folder",
    }]);
    expect(calls.filter(c => c.url.endsWith("/v1/workspaces/open"))).toHaveLength(0);
  });

  it("lets an expired task folder be replaced without editing the draft or its judgment", async () => {
    await i18n.changeLanguage("en");
    stubFetch({ ...snapshot([]), desktop_workspace: "/old/folder" }, [assets, catalog]);
    const baseFetch = globalThis.fetch;
    const submissions: Array<{ workspace: string }> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method !== "POST" || !url.endsWith("/v1/tasks")) return baseFetch(url, init);
      const body = JSON.parse(String(init.body));
      submissions.push(body);
      return { json: async () => body.workspace === "/old/folder"
        ? { ok: false, code: "task_workspace_invalid" } : postTask.json } as Response;
    }));
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    const text = screen.getByTestId<HTMLTextAreaElement>("tasks-create-text");
    fireEvent.change(text, { target: { value: "Use this judgment to organize the draft" } });
    fireEvent.click(screen.getByTestId("tasks-create-mode-selected"));
    fireEvent.click(await screen.findByTestId("tasks-create-asset-asset:work:a@1.0.0"));
    const judgment = await screen.findByTestId<HTMLInputElement>("tasks-create-judgment-opening");
    fireEvent.click(judgment);
    const submit = screen.getByTestId<HTMLButtonElement>("tasks-create-submit");
    fireEvent.click(submit);
    expect((await screen.findByTestId("tasks-create-error")).textContent).toContain("This task folder is unavailable.");
    expect(submit.disabled).toBe(true);
    expect(text.value).toBe("Use this judgment to organize the draft");
    expect(judgment.checked).toBe(true);

    fireEvent.click(screen.getByTestId("tasks-create-workspace"));
    fireEvent.change(screen.getByTestId("task-workspace-path"), { target: { value: "/replacement/folder" } });
    fireEvent.click(screen.getByTestId("task-workspace-select"));
    expect(submissions).toHaveLength(1);
    fireEvent.click(submit);
    await screen.findByTestId("tasks-created-note");
    expect(submissions).toEqual([submissions[0], { ...submissions[0], workspace: "/replacement/folder" }]);
  });

  it("creates with only the last judgment chosen from an explicit enabled asset and exact version", async () => {
    const calls = stubFetch(snapshot([]), [assets, catalog, postTask]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.click(screen.getByTestId("tasks-create-mode-selected"));
    const asset = await screen.findByTestId("tasks-create-asset-asset:work:a@1.0.0");
    fireEvent.change(screen.getByTestId("tasks-create-text"), { target: { value: "用判断整理" } });
    fireEvent.click(screen.getByTestId("tasks-create-submit"));
    expect(calls.filter(c => c.method === "POST" && c.url.endsWith("/v1/tasks"))).toHaveLength(0);
    fireEvent.click(asset);
    const opening = await screen.findByTestId<HTMLInputElement>("tasks-create-judgment-opening");
    const structure = screen.getByTestId<HTMLInputElement>("tasks-create-judgment-structure");
    expect(screen.getByRole("group", { name: "选择一条判断" })).toBeTruthy();
    expect(opening.type).toBe("radio");
    expect(opening.name).toBe(structure.name);
    fireEvent.click(opening);
    fireEvent.click(structure);
    expect(opening.checked).toBe(false);
    expect(structure.checked).toBe(true);
    fireEvent.click(screen.getByTestId("tasks-create-submit"));
    await waitFor(() => expect(
      calls.some(c => c.method === "POST" && c.url.endsWith("/v1/tasks")),
    ).toBe(true));
    const post = calls.find(c => c.method === "POST" && c.url.endsWith("/v1/tasks"));
    expect(post?.body).toEqual({
      text: "用判断整理",
      selection: {
        asset_id: "asset:work:a",
        asset_version: "1.0.0",
        judgment_ids: ["structure"],
      },
    });
    await screen.findByTestId("tasks-created-note");
    expect(screen.queryByTestId("tasks-create-panel")).toBeNull();
  });

  it("offers multiple checkboxes only when the server allows them and enforces its limit", async () => {
    const calls = stubFetch({ ...snapshot([]), max_judgment_ids: 2 }, [assets, catalog, postTask]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.change(screen.getByTestId("tasks-create-text"), { target: { value: "用两条判断整理" } });
    fireEvent.click(screen.getByTestId("tasks-create-mode-selected"));
    fireEvent.click(await screen.findByTestId("tasks-create-asset-asset:work:a@1.0.0"));
    const opening = await screen.findByTestId<HTMLInputElement>("tasks-create-judgment-opening");
    const structure = screen.getByTestId<HTMLInputElement>("tasks-create-judgment-structure");
    const examples = screen.getByTestId<HTMLInputElement>("tasks-create-judgment-examples");
    expect(screen.getByRole("group", { name: "选择判断（最多 2 条）" })).toBeTruthy();
    expect(opening.type).toBe("checkbox");
    fireEvent.click(opening);
    fireEvent.click(structure);
    expect(examples.disabled).toBe(true);
    fireEvent.click(opening);
    expect(examples.disabled).toBe(false);
    fireEvent.click(examples);
    fireEvent.click(screen.getByTestId("tasks-create-submit"));
    await screen.findByTestId("tasks-created-note");
    const post = calls.find(c => c.method === "POST" && c.url.endsWith("/v1/tasks"));
    expect(post?.body).toEqual({
      text: "用两条判断整理",
      selection: {
        asset_id: "asset:work:a", asset_version: "1.0.0", judgment_ids: ["structure", "examples"],
      },
    });
  });

  it("keeps the judgments of the current version when an older catalog responds late", async () => {
    const respond = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response;
    let finishOlderRead!: (value: Response) => void;
    const olderRead = new Promise<Response>(resolve => { finishOlderRead = resolve; });
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/v1/library/assets")) {
        const first = assets.json.assets[0];
        return respond({ ok: true, assets: [first, { ...first, version: "1.1.0" }] });
      }
      if (url.endsWith("/v1/library/native-read")) {
        if (JSON.parse(String(init?.body)).version === "1.0.0") return olderRead;
        return respond({ ok: true, catalog: [{ judgment_id: "new-version", focus: "新版本的判断" }] });
      }
      return respond(snapshot([]));
    }));
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.click(screen.getByTestId("tasks-create-mode-selected"));
    fireEvent.click(await screen.findByTestId("tasks-create-asset-asset:work:a@1.0.0"));
    fireEvent.click(screen.getByTestId("tasks-create-asset-asset:work:a@1.1.0"));
    await screen.findByTestId("tasks-create-judgment-new-version");
    await act(async () => { finishOlderRead(respond(catalog.json)); });
    expect(screen.getByTestId("tasks-create-judgment-new-version")).toBeTruthy();
    expect(screen.queryByTestId("tasks-create-judgment-opening")).toBeNull();
  });

  it.each([
    ["zh", "KDNA_TASK_CONTEXT_TOO_LARGE", "请减少选择、改选其他判断，或选择“不使用判断”。"],
    ["en", "KDNA_TASK_READ_BUDGET", "Choose fewer, choose a different judgment, or select “Do not use judgments”."],
    ["zh", "KDNA_TASK_SELECTION_SINGLE_JUDGMENT_REQUIRED", "请改为选择一条后重试。"],
  ])("retains the draft and suggests a recovery in %s when creation returns %s", async (language, code, message) => {
    await i18n.changeLanguage(language);
    stubFetch({ ...snapshot([]), max_judgment_ids: 2 }, [assets, catalog, {
      ...postTask, ok: false, json: { ok: false, code, error: "internal sidecar response" },
    }]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    const draft = screen.getByTestId<HTMLTextAreaElement>("tasks-create-text");
    fireEvent.change(draft, { target: { value: "A draft to keep" } });
    fireEvent.click(screen.getByTestId("tasks-create-mode-selected"));
    fireEvent.click(await screen.findByTestId("tasks-create-asset-asset:work:a@1.0.0"));
    const opening = await screen.findByTestId<HTMLInputElement>("tasks-create-judgment-opening");
    const structure = screen.getByTestId<HTMLInputElement>("tasks-create-judgment-structure");
    fireEvent.click(opening);
    fireEvent.click(structure);
    fireEvent.click(screen.getByTestId("tasks-create-submit"));
    const error = await screen.findByTestId("tasks-create-error");
    expect(error.textContent).toContain(message);
    expect(screen.getByText(code).closest("details")?.open).toBe(false);
    expect(screen.queryByText("internal sidecar response")).toBeNull();
    expect(draft.value).toBe("A draft to keep");
    expect(opening.checked).toBe(true);
    expect(structure.checked).toBe(true);
    fireEvent.click(opening);
    expect(screen.queryByTestId("tasks-create-error")).toBeNull();
    expect(draft.value).toBe("A draft to keep");
  });

  it("creates with the explicit do-not-use choice and never implies legacy", async () => {
    const calls = stubFetch(snapshot([]), [
      { match: "/v1/tasks", method: "POST", json: { ok: true, created: true, task: task() } },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.change(screen.getByTestId("tasks-create-text"), { target: { value: "不用判断" } });
    fireEvent.click(screen.getByTestId("tasks-create-mode-none"));
    expect(screen.getByTestId("tasks-create-none-note")).toBeTruthy();
    fireEvent.click(screen.getByTestId("tasks-create-submit"));
    await waitFor(() => expect(
      calls.some(c => c.method === "POST" && c.url.endsWith("/v1/tasks")),
    ).toBe(true));
    const post = calls.find(c => c.method === "POST" && c.url.endsWith("/v1/tasks"));
    expect(post?.body).toEqual({ text: "不用判断", selection: "none" });
  });

  it("shows a disabled asset but does not let it be selected", async () => {
    stubFetch(snapshot([]), [
      {
        match: "/v1/library/assets", method: "GET",
        json: { ok: true, assets: [{
          asset_id: "asset:work:off", version: "1.0.0", title: "已禁用", summary: "",
          domain: "", language: "zh", keywords: [], state: "disabled", source: "work-authoring",
        }] },
      },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.click(await screen.findByTestId("tasks-create-mode-selected"));
    const asset = (await screen.findByTestId("tasks-create-asset-asset:work:off@1.0.0")) as HTMLButtonElement;
    expect(asset.disabled).toBe(true);
    expect(screen.getByTestId("tasks-create-asset-disabled-asset:work:off@1.0.0")).toBeTruthy();
  });

  it("never offers a protected asset for task selection (F4-2a boundary)", async () => {
    stubFetch(snapshot([]), [
      {
        match: "/v1/library/assets", method: "GET",
        json: { ok: true, assets: [
          {
            asset_id: "asset:work:secret", version: "1.0.0", title: "个人判断", summary: "",
            domain: "", language: "zh", keywords: [], state: "enabled", source: "work-protected",
            protected: true, requires_decryption: true,
          },
          {
            asset_id: "asset:work:open", version: "1.0.0", title: "公开判断", summary: "",
            domain: "", language: "zh", keywords: [], state: "enabled", source: "work-authoring",
          },
        ] },
      },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.click(await screen.findByTestId("tasks-create-mode-selected"));
    await screen.findByTestId("tasks-create-asset-asset:work:open@1.0.0");
    expect(screen.queryByTestId("tasks-create-asset-asset:work:secret@1.0.0")).toBeNull();
  });

  it("shows the empty state when every library asset is protected", async () => {
    stubFetch(snapshot([]), [
      {
        match: "/v1/library/assets", method: "GET",
        json: { ok: true, assets: [{
          asset_id: "asset:work:secret", version: "1.0.0", title: "个人判断", summary: "",
          domain: "", language: "zh", keywords: [], state: "enabled", source: "work-protected",
          protected: true, requires_decryption: true,
        }] },
      },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    await screen.findByTestId("tasks-empty");
    fireEvent.click(screen.getByTestId("tasks-create-open"));
    fireEvent.click(await screen.findByTestId("tasks-create-mode-selected"));
    expect(await screen.findByTestId("tasks-create-assets-empty")).toBeTruthy();
    expect(screen.queryByTestId("tasks-create-asset-asset:work:secret@1.0.0")).toBeNull();
  });
});

const detailTask = (over: Record<string, unknown> = {}) => ({
  ...task({ state: "answered" }),
  judgment: {
    mode: "selected",
    legacy: false,
    explicit: true,
    selection: {
      asset_id: "asset:work:a",
      asset_version: "1.0.0",
      judgment_ids: ["opening"],
    },
    asset: {
      asset_id: "asset:work:a", version: "1.0.0", title: "判断测试",
      state: "enabled", asset_sha256: "sha256:asset",
    },
    read: {
      channel: "read_envelope", status: "ready",
      snapshot_id: "section-snapshot:1", receipt: { receipt_id: "retained-receipt:1" },
      tuple: { read: "0.13.3" }, budget: { limit_bytes: 1000000 },
      diagnostics: [], body_bytes: 1234, asset_sha256: "sha256:asset",
    },
    hashes: {
      content_sha256: "sha256:content",
      prepared_block_sha256: "sha256:block",
      bytes: 13926,
    },
    attempts: [{
      n: 1, at: "2026-10-20T00:00:00Z", session_id: "__task__t0123456789ab",
      mode: "selected", content_sha256: "sha256:content",
      prepared_block_sha256: "sha256:block", bytes: 13926,
      read: { channel: "read_envelope", status: "ready",
        snapshot_id: "section-snapshot:1", receipt_id: "retained-receipt:1" },
    }],
  },
  ...over,
});

describe("task detail and cold reopen", () => {
  it("shows the parked overwrite and opens the saved draft through the historical reader", async () => {
    const pending_prompt = { id: "overwrite", kind: "approval", path: "notice.md", overwrite: true } as const;
    const saved_artifacts = [{
      path: "notice.md", name: "notice.md", kind: "markdown", size: 18, modified_at: 1, history_status: "recorded",
    }];
    const calls = stubFetch(snapshot([task({ pending_prompt })]), [
      { match: "/v1/tasks/t0123456789ab", method: "GET", json: {
        ok: true, task: detailTask({ state: "running", pending_prompt, saved_artifacts }),
      } },
      { match: "/artifacts/read?path=notice.md&history=true", method: "GET", json: {
        ok: true, historical: true, path: "notice.md", kind: "markdown", content: "# 保留的公告",
      } },
      { match: "/cancel", method: "POST", json: { ok: true, changed: true } },
    ]);
    const onOpenInbox = vi.fn();
    render(<TasksView onOpenSession={vi.fn()} onOpenInbox={onOpenInbox} />);
    expect((await screen.findByTestId("task-state-t0123456789ab")).textContent).toBe("等待审批");
    fireEvent.click(screen.getByTestId("task-detail-t0123456789ab"));
    expect(await screen.findByText(/覆盖 notice\.md/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "查看待处理事项" }));
    expect(onOpenInbox).toHaveBeenCalledWith("overwrite");
    fireEvent.click(screen.getByRole("button", { name: "notice.md" }));
    expect(await screen.findByText("保留的公告")).toBeTruthy();
    expect(calls.some(call => call.url.includes("path=notice.md&history=true"))).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "返回任务详情" }));
    fireEvent.click(screen.getByRole("button", { name: "停止后续工作" }));
    await waitFor(() => expect(calls.filter(call => call.method === "POST")).toHaveLength(1));
    expect(calls.find(call => call.method === "POST")?.url).toMatch(/\/cancel$/);
  });

  it("opens a fresh exact read for the judgment saved on the task", async () => {
    stubFetch(snapshot([task()]), [
      { match: "/v1/tasks/t0123456789ab", method: "GET", json: { ok: true, task: detailTask() } },
      {
        match: "/v1/library/native-read", method: "POST",
        json: { ok: true, channel: "read_envelope", status: "catalog_only",
          catalog: [{ judgment_id: "opening", focus: "先做什么？" }],
          asset: { asset_id: "asset:work:a", asset_version: "1.0.0" },
          tuple: { read: "0.13.3" }, budget: {} },
      },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-detail-t0123456789ab"));
    expect((await screen.findByTestId("task-detail-mode")).textContent).toContain("已选择判断");
    expect(screen.getByTestId("task-detail-asset-id").textContent).toBe("asset:work:a");
    expect(screen.getByTestId("task-detail-asset-version").textContent).toBe("1.0.0");
    expect(screen.getByTestId("task-judgment-read-scope").textContent).toContain("opening");
    expect(screen.getByTestId("task-detail-snapshot").textContent).toContain("section-snapshot:1");
    expect(screen.getByTestId("task-detail-receipt").textContent).toContain("retained-receipt:1");
    expect(screen.getByTestId("task-detail-content-sha").textContent).toBe("sha256:content");
    expect(screen.getByTestId("task-detail-block-sha").textContent).toBe("sha256:block");
    expect(screen.getByTestId("task-detail-bytes").textContent).toBe("13926");
    expect(screen.getByTestId("task-detail-attempt-1").textContent).toContain("section-snapshot:1");

    fireEvent.click(screen.getByTestId("task-detail-body-open"));
    const reader = await screen.findByTestId("kdna-real-reader");
    expect(reader.getAttribute("data-reader-entry")).toBe("judgment");
    expect(reader.getAttribute("data-reader-tab-id")).toBe("task-read-asset:work:a@1.0.0");
  });

  it.each(["exact", "different version", "different digest"])(
    "shows author wording only from the original task asset (%s)",
    async (catalog) => {
      const original = detailTask();
      const digest = `sha256:${"8".repeat(64)}`;
      const fixture = {
        ...original,
        judgment: {
          ...original.judgment,
          asset: { ...original.judgment.asset, asset_sha256: digest },
          read: { ...original.judgment.read, asset_sha256: digest, body_judgment_ids: ["opening", "linked"] },
        },
      };
      const calls = stubFetch(snapshot([task()]), [
        { match: "/v1/tasks/t0123456789ab", method: "GET", json: { ok: true, task: fixture } },
        { match: "/v1/library/native-read", method: "POST", json: {
          ok: true,
          asset: { asset_id: "asset:work:a", asset_version: catalog === "different version" ? "1.0.1" : "1.0.0" },
          asset_sha256: catalog === "different digest" ? `sha256:${"f".repeat(64)}` : digest,
          catalog: [{ judgment_id: "opening", focus: "先做什么？" }, { judgment_id: "linked", focus: "补一个来源" },
            { judgment_id: "index-only", focus: "只在目录中出现" }],
        } },
      ]);
      render(<TasksView onOpenSession={vi.fn()} />);
      fireEvent.click(await screen.findByTestId("task-detail-t0123456789ab"));
      await waitFor(() => expect(calls.some(call => call.url.includes("/v1/library/native-read") &&
        (call.body as { catalog_asset_sha256?: string })?.catalog_asset_sha256 === digest)).toBe(true));
      const scope = await screen.findByTestId("task-judgment-read-scope");
      if (catalog === "exact") {
        expect((await screen.findByText("先做什么？")).closest("details")).toBeNull();
        expect(screen.getByText("补一个来源").closest("details")).toBeNull();
      } else {
        expect(scope.textContent).toContain("opening");
        expect(scope.textContent).toContain("linked");
        expect(screen.queryByText("先做什么？")).toBeNull();
        expect(screen.queryByText("补一个来源")).toBeNull();
      }
      expect(screen.queryByText("只在目录中出现")).toBeNull();
    },
  );

  it("labels none and legacy records without pretending they are selected", async () => {
    stubFetch(snapshot([task({ task_id: "tnone" }), task({ task_id: "tlegacy" })]), [
      { match: "/v1/tasks/tnone", method: "GET", json: { ok: true, task: {
        ...task({ task_id: "tnone", state: "answered" }),
        judgment: { mode: "none", legacy: false, explicit: true,
          selection: null, asset: null, read: null, hashes: null, attempts: [] },
      } } },
      { match: "/v1/tasks/tlegacy", method: "GET", json: { ok: true, task: {
        ...task({ task_id: "tlegacy", state: "answered" }),
        judgment: { mode: "legacy", legacy: true, explicit: false,
          selection: null, asset: null, read: null, hashes: null, attempts: [],
          note: "no task-level selection" },
      } } },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-detail-tnone"));
    expect((await screen.findByTestId("task-detail-mode")).textContent).toContain("本次不使用判断");
    expect(screen.getByTestId("task-detail-none-note")).toBeTruthy();
    expect(screen.getByTestId("task-detail-body-unavailable")).toBeTruthy();
    fireEvent.click(screen.getByTestId("task-detail-back"));
    fireEvent.click(await screen.findByTestId("task-detail-tlegacy"));
    expect((await screen.findByTestId("task-detail-mode")).textContent).toContain("旧任务");
    expect(screen.getByTestId("task-detail-legacy-note")).toBeTruthy();
    expect(screen.queryByTestId("task-detail-body-open")).toBeNull();
  });

  it("shows a binding execution failure with its stable code", async () => {
    stubFetch(snapshot([task()]), [
      { match: "/v1/tasks/t0123456789ab", method: "GET", json: { ok: true, task: detailTask({
        state: "failed",
        failure_kind: "kdna_binding_unavailable",
        error: "KDNA_TASK_BINDING_ASSET_CHANGED: the selected asset file changed",
      }) } },
    ]);
    render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-detail-t0123456789ab"));
    expect((await screen.findByTestId("task-detail-failure-code")).textContent).toBe("KDNA_TASK_BINDING_ASSET_CHANGED");
    const bindingFailure = screen.getByTestId("task-detail-binding-failure");
    expect(bindingFailure.textContent).toContain("判断绑定不可用");
    expect(bindingFailure.textContent).toContain("没有执行");
    expect(bindingFailure.textContent).not.toContain("the selected asset file changed");
    expect(screen.getByTestId("task-detail-failure-raw").textContent).toContain("the selected asset file changed");
    expect(screen.getByTestId("task-detail-mode").textContent).toContain("已选择判断");
  });

  it("shows a localized binding failure in the list without raw English up front", async () => {
    stubFetch(snapshot([task({
      state: "failed",
      failure_kind: "kdna_binding_unavailable",
      error: "KDNA_TASK_BINDING_ASSET_CHANGED: the selected asset file changed",
    })]));
    render(<TasksView onOpenSession={vi.fn()} />);
    const summary = await screen.findByTestId("task-error-summary-t0123456789ab");
    expect(summary.textContent).toContain("判断绑定不可用");
    expect(summary.textContent).toContain("没有执行");
    expect(summary.textContent).toContain("KDNA_TASK_BINDING_ASSET_CHANGED");
    expect(summary.textContent).not.toContain("the selected asset file changed");
    expect(screen.getByTestId("task-error-raw-t0123456789ab").textContent).toContain(
      "the selected asset file changed",
    );
  });

  it("re-reads the same persisted detail after a remount (cold reopen)", async () => {
    stubFetch(snapshot([task()]), [
      { match: "/v1/tasks/t0123456789ab", method: "GET", json: { ok: true, task: detailTask() } },
    ]);
    const first = render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-detail-t0123456789ab"));
    expect((await screen.findByTestId("task-detail-block-sha")).textContent).toBe("sha256:block");
    first.unmount();
    render(<TasksView onOpenSession={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("task-detail-t0123456789ab"));
    expect((await screen.findByTestId("task-detail-block-sha")).textContent).toBe("sha256:block");
    expect(screen.getByTestId("task-detail-attempt-1")).toBeTruthy();
  });
});
