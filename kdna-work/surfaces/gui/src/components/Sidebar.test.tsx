import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Sidebar } from "./Sidebar";
import i18n, { initI18n } from "../i18n";

initI18n();
import type { SessionInfo } from "../types";

// Hermetic fetch stub routing by URL substring + method; records calls for POST assertions.
type Call = { url: string; method: string; body: any };

function stubFetch(routes: { match: string; method?: string; json: any }[]) {
  const calls: Call[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method || "GET").toUpperCase();
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    for (const r of routes) {
      if (url.includes(r.match) && (!r.method || r.method === method)) {
        return { ok: true, json: async () => r.json } as Response;
      }
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

const PERSONAS = {
  personas: [
    { id: "cowork", name: "kdna work", icon: "cowork", tagline: "general assistant", family: "knowledge", enabled: true, surfaced: true, default: true },
    { id: "ops", name: "Ops", icon: "ops", tagline: "incidents, runbooks", family: "code", enabled: true, surfaced: true, default: false },
    { id: "code", name: "Code", icon: "code", tagline: "repository work", family: "code", enabled: true, surfaced: true, default: false },
    { id: "secret", name: "Disabled One", icon: "cowork", tagline: "off", family: "knowledge", enabled: false, surfaced: false, default: false },
  ],
};

const SESSIONS: SessionInfo[] = [
  { session_id: "s-ops-1", title: "incident watch", workspace: "/w", agent: "ops", model: "m", mode: "interactive", updated_at: "2026-06-29", messages: 2 },
  { session_id: "s-cowork-1", title: "hi there", workspace: "", agent: "cowork", model: "m", mode: "interactive", updated_at: "2026-06-29", messages: 1 },
];

const baseProps = {
  agent: "cowork",
  workspace: "",
  surfaces: { cowork: true, chat: false, code: false },
  sessions: SESSIONS,
  projects: [],
  activeSession: "s-cowork-1",
  onSwitchAgent: vi.fn(),
  onNewSession: vi.fn(),
  onSelectSession: vi.fn(),
  onNewProject: vi.fn(),
  onRenameSession: vi.fn(),
  onDeleteSession: vi.fn(),
  onArchiveSession: vi.fn(),
  onTogglePin: vi.fn(),
  onManage: vi.fn(),
  onOpenPersona: vi.fn(),
  onManagePersonas: vi.fn(),
  onOpenScheduled: vi.fn(),
  onOpenEmployees: vi.fn(),
  onOpenTasks: vi.fn(),
  tasksActive: false,
  onOpenAutomation: vi.fn(),
  onOpenIntegrations: vi.fn(),
  onOpenAudit: vi.fn(),
  onOpenGoals: vi.fn(),
  onOpenInbox: vi.fn(),
  onOpenUpdateCenter: vi.fn(),
  mode: "work" as const,
  onModeChange: vi.fn(),
  scheduledActive: false,
  integrationsActive: false,
  auditActive: false,
  goalsActive: false,
  inboxActive: false,
  employeesActive: false,
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("account menu lifecycle", () => {
  it("opens the account page directly from a signed-out menu", async () => {
    stubFetch([{ match: "/v1/wall/status", json: { enabled: false, signed_in: false } }]);
    const onOpenAccount = vi.fn();
    render(<Sidebar {...baseProps} onOpenAccount={onOpenAccount} />);
    fireEvent.click(await screen.findByTestId("account-row"));
    fireEvent.click(within(screen.getByTestId("account-menu")).getByRole("button", { name: i18n.t("shell.signInOptional") }));
    expect(onOpenAccount).toHaveBeenCalledOnce();
  });

  it("keeps the signed-in account when logout is not confirmed", async () => {
    stubFetch([
      { match: "/v1/wall/status", json: { enabled: true, signed_in: true, email: "kept@synthetic.test" } },
      { match: "/v1/wall/logout", method: "POST", json: { ok: false, vault_unavailable: true } },
    ]);
    const changed = vi.fn(); window.addEventListener("coworker:wall-changed", changed);
    try {
      render(<Sidebar {...baseProps} />);
      await waitFor(() => expect(screen.getByTestId("account-row").textContent).toContain("Kept"));
      fireEvent.click(screen.getByTestId("account-row"));
      fireEvent.click(within(screen.getByTestId("account-menu")).getByRole("button", { name: i18n.t("shell.signOut") }));
      await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(i18n.t("account.signOutFailed")));
      expect(changed).not.toHaveBeenCalled();
      expect(screen.getByTestId("account-row").textContent).toContain("Kept");
    } finally { window.removeEventListener("coworker:wall-changed", changed); }
  });
});

describe.each(["flat", "grouped"])("Quiet session activity (%s)", layout => {
  const active: SessionInfo = { ...SESSIONS[1], liveness: "working", updated_at: "2026-09-29 01:00:00" };
  const idle: SessionInfo = { ...SESSIONS[1], session_id: "s-idle", title: "Idle with pending approval", liveness: "idle", attention: 4 };
  const sleeping: SessionInfo = { ...SESSIONS[1], session_id: "s-sleeping", title: "Waiting for next run", liveness: "sleeping" };

  function routes() {
    stubFetch([{ match: "/v1/personas", json: PERSONAS }, { match: "/v1/settings", json: { nav_layout: layout } }]);
  }

  it("uses one status position for running then unread, leaves idle rows quiet, and preserves navigation", async () => {
    routes();
    const unread = new Set([active.session_id]);
    const { rerender } = render(<Sidebar {...baseProps} sessions={[active, idle, sleeping]} unreadSessions={unread} />);
    // The Ops accordion exists only after the grouped preference and personas have loaded.
    if (layout === "grouped") await screen.findByText("Ops", { exact: true });
    const status = await screen.findByTestId(`session-activity-${active.session_id}`);
    const row = screen.getByText(active.title!).closest(".group") as HTMLElement;
    const position = status.parentElement;
    expect(status.getAttribute("data-state")).toBe("running");
    expect(status.getAttribute("aria-label")).toBe(i18n.t("shell.workingNow"));
    expect(within(row).getAllByRole("img")).toHaveLength(1);
    expect(within(row).queryByRole("img", { name: i18n.t("shell.unreadReply") })).toBeNull();
    for (const session of [idle, sleeping]) {
      const quietRow = screen.getByText(session.title!).closest(".group") as HTMLElement;
      expect(within(quietRow).queryByRole("img")).toBeNull();
      expect(quietRow.textContent).toBe(session.title);
    }
    expect(screen.queryByTestId("session-row-time")).toBeNull();
    expect(row.textContent).toBe(active.title);

    rerender(<Sidebar {...baseProps} sessions={[{ ...active, liveness: "idle" }, idle, sleeping]} unreadSessions={unread} />);
    const reply = screen.getByTestId(`session-activity-${active.session_id}`);
    expect(reply.getAttribute("data-state")).toBe("unread");
    expect(reply.getAttribute("aria-label")).toBe(i18n.t("shell.unreadReply"));
    expect(reply.parentElement).toBe(position);
    expect(within(row).getAllByRole("img")).toHaveLength(1);
    fireEvent.click(screen.getByText(active.title!));
    expect(baseProps.onSelectSession).toHaveBeenCalledWith(active.session_id, active.workspace, active.agent);

    rerender(<Sidebar {...baseProps} sessions={[{ ...active, liveness: "idle" }, idle, sleeping]} unreadSessions={new Set()} />);
    expect(screen.queryByTestId(`session-activity-${active.session_id}`)).toBeNull();
    expect(within(row).queryByRole("img")).toBeNull();
  });

  it("keeps the layout's existing ordering without displaying timestamps", async () => {
    routes();
    const older = { ...idle, updated_at: "2026-09-28T23:00:00Z" };
    const newer = { ...sleeping, updated_at: "2026-09-29T01:00:00Z" };
    render(<Sidebar {...baseProps} sessions={[older, newer]} />);
    if (layout === "grouped") await screen.findByText("Ops", { exact: true });
    const newerTitle = await screen.findByText(newer.title!);
    const olderTitle = screen.getByText(older.title!);
    // Flat sorts by recency; grouped keeps the order supplied by the session store.
    const [first, second] = layout === "flat" ? [newerTitle, olderTitle] : [olderTitle, newerTitle];
    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const title of [newerTitle, olderTitle]) expect(title.closest(".group")?.textContent).toBe(title.textContent);
    expect(screen.queryByTestId("session-row-time")).toBeNull();
  });
});

describe("Sidebar group/filter control", () => {
  it("keeps the named Super Assistant strictly inside WORK mode and hides it in KDNA mode", () => {
    stubFetch([]);
    const open = vi.fn();
    const assistant = { assistantName: "小知", onOpenAssistant: open };
    const { rerender } = render(<Sidebar {...baseProps} {...assistant} assistantActive />);
    const moreTools = screen.getByTestId("nav-more-tools");
    expect(moreTools.hasAttribute("open")).toBe(false);
    expect(within(moreTools).queryByTestId("nav-super-assistant")).toBeNull();
    expect(screen.queryByTestId("nav-more-tools-dot")).toBeNull();
    const entry = screen.getByTestId("nav-super-assistant");
    expect(entry.textContent).toContain("小知");
    expect(entry.textContent).toContain("超级助手");
    expect(entry.getAttribute("aria-current")).toBe("page");
    fireEvent.click(entry);
    expect(open).toHaveBeenCalledTimes(1);
    rerender(<Sidebar {...baseProps} {...assistant} mode="kdna" />);
    expect(screen.queryByTestId("nav-super-assistant")).toBeNull();
  });
  it("choosing Persona persists via setNavLayout and switches to the per-persona accordion", async () => {
    const calls = stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
      { match: "/v1/settings/nav-layout", method: "POST", json: { ok: true, nav_layout: "grouped" } },
    ]);
    render(<Sidebar {...baseProps} />);

    // personas load drives the surfaces; the RECENT header's group/filter control is always present.
    const control = await screen.findByLabelText("分组和筛选会话");

    // Open the popover and choose "Group by → Persona".
    fireEvent.click(control);
    fireEvent.click(await screen.findByText("按人格"));

    // POSTs the new layout pref.
    await waitFor(() => {
      const post = calls.find((c) => c.method === "POST" && c.url.includes("/v1/settings/nav-layout"));
      expect(post).toBeTruthy();
      expect(post!.body).toMatchObject({ nav_layout: "grouped" });
    });

    // Close the popover (it stays open so you can group AND filter in one visit) before asserting
    // the accordion — otherwise "Ops" also matches the filter-by-coworker checkbox.
    fireEvent.click(control);

    // Grouped view = the per-persona accordion. The Ops header appears; expanding it lists its
    // session. (Persona configuration moved to Settings ▸ Personas, so there is no header gear.)
    const opsHeader = await screen.findByText("Ops");
    fireEvent.click(opsHeader);
    expect(screen.getByText("incident watch")).toBeTruthy();
    expect(screen.queryByTitle("About the Ops persona")).toBeNull();
  });
});

describe("Chronological list row actions (⋮ menu)", () => {
  // The Recent list sorts by updated_at desc with store order breaking ties, so index 0 = s-ops-1.
  const openOpsMenu = () => fireEvent.click(screen.getAllByTestId("row-menu")[0]);

  it("rename / pin / archive / two-step delete all live behind the row's single kebab", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} />);
    await screen.findByText("incident watch"); // flat Recent list rendered

    // Rename: menu item → inline input → Enter commits.
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-rename"));
    const input = screen.getByDisplayValue("incident watch");
    fireEvent.change(input, { target: { value: "war room" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(baseProps.onRenameSession).toHaveBeenCalledWith("s-ops-1", "war room");

    // Pin moved inside the menu (unpinned session → "Pin").
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-pin"));
    expect(baseProps.onTogglePin).toHaveBeenCalledWith("s-ops-1", true);

    // Archive.
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-archive"));
    expect(baseProps.onArchiveSession).toHaveBeenCalledWith("s-ops-1", true);

    // Delete opens an explicit confirmation modal (and closes the kebab menu); canceling does
    // not delete, Archive-instead archives safely, and Confirm permanently deletes.
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-delete"));
    expect(baseProps.onDeleteSession).not.toHaveBeenCalled();
    expect(screen.queryByTestId("row-menu-delete")).toBeNull();
    expect(screen.getByTestId("session-delete-modal").textContent).toContain("incident watch");

    // Cancel closes the modal without deleting.
    fireEvent.click(screen.getByTestId("session-delete-cancel"));
    expect(screen.queryByTestId("session-delete-modal")).toBeNull();
    expect(baseProps.onDeleteSession).not.toHaveBeenCalled();

    // Escape closes the modal without deleting.
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-delete"));
    expect(screen.getByTestId("session-delete-modal")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("session-delete-modal")).toBeNull();
    expect(baseProps.onDeleteSession).not.toHaveBeenCalled();

    // Archive-instead closes the modal and archives safely instead of deleting.
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-delete"));
    fireEvent.click(screen.getByTestId("session-delete-archive-instead"));
    expect(screen.queryByTestId("session-delete-modal")).toBeNull();
    expect(baseProps.onArchiveSession).toHaveBeenCalledTimes(2);
    expect(baseProps.onArchiveSession).toHaveBeenLastCalledWith("s-ops-1", true);
    expect(baseProps.onDeleteSession).not.toHaveBeenCalled();

    // Confirm closes the modal and deletes the session.
    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-delete"));
    fireEvent.click(screen.getByTestId("session-delete-confirm"));
    expect(screen.queryByTestId("session-delete-modal")).toBeNull();
    expect(baseProps.onDeleteSession).toHaveBeenCalledWith("s-ops-1");
  });

  it("the kebab and its menu never select the row; Escape closes the menu", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} />);
    await screen.findByText("incident watch");

    openOpsMenu();
    fireEvent.click(screen.getByTestId("row-menu-pin"));
    expect(baseProps.onSelectSession).not.toHaveBeenCalled();

    openOpsMenu();
    expect(screen.getByTestId("row-menu-rename")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("row-menu-rename")).toBeNull();
  });
});

describe("From Slack group (§31)", () => {
  const SLACK_SESSION: SessionInfo = {
    session_id: "s-slack-1",
    title: "#general — check the deploy?",
    workspace: "",
    agent: "cowork",
    model: "m",
    mode: "interactive",
    updated_at: "2026-07-13",
    messages: 2,
    origin: "slack",
    origin_label: "#general · T0AB",
  };

  it("mention-spawned sessions remain directly navigable in Recent without a separate source band or glyph", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} sessions={[...SESSIONS, SLACK_SESSION]} />);
    await screen.findByText("incident watch"); // flat Recent rendered

    // No collapsed band — the session sits directly in the Recent list, exactly once…
    expect(screen.queryByTestId("from-slack-toggle")).toBeNull();
    const row = await screen.findByText("#general — check the deploy?");
    expect(screen.getAllByText("#general — check the deploy?")).toHaveLength(1);

    // Source metadata does not add another permanent indicator to an idle row.
    const cluster = row.closest(".group");
    expect(cluster?.querySelector('[data-logo="slack"]')).toBeNull();
    fireEvent.click(row);
    expect(baseProps.onSelectSession).toHaveBeenCalledWith("s-slack-1", "", "cowork");
  });
});

describe("New-task rail row", () => {
  it("collapses to a plain button when only one persona is enabled", async () => {
    stubFetch([
      {
        match: "/v1/personas",
        method: "GET",
        json: { personas: [PERSONAS.personas[0], PERSONAS.personas[3]] }, // cowork + a disabled one
      },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    const { container } = render(<Sidebar {...baseProps} />);
    await screen.findByText("incident watch");

    // No ▾ — nothing to pick; the primary button starts the sole enabled persona.
    await waitFor(() => expect(screen.queryByLabelText("选择特定人格开始")).toBeNull());
    fireEvent.click(container.querySelector('[data-testid="rail-new-task"]')!);
    expect(baseProps.onNewSession).toHaveBeenCalledWith("cowork");
  });

  it("primary starts the last-used persona; the menu lists enabled personas + Manage personas…", async () => {
    localStorage.setItem("ocw.flag.personas", "1"); // Manage entry is launch-flagged off
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    const { container } = render(<Sidebar {...baseProps} />);
    await screen.findByLabelText("分组和筛选会话");

    // Primary action → a new session with the current (last-used) persona.
    fireEvent.click(container.querySelector('[data-testid="rail-new-task"]')!);
    expect(baseProps.onNewSession).toHaveBeenCalledWith("cowork");

    // ▾ opens the persona menu: enabled personas appear, the disabled one does not, plus a manage entry.
    fireEvent.click(screen.getByLabelText("选择特定人格开始"));
    const menu = (await screen.findByText("选择身份开始会话")).closest(".newsplit-menu") as HTMLElement;
    const w = within(menu);
    expect(w.getByText("Ops")).toBeTruthy();
    expect(w.getByText("Code")).toBeTruthy();
    expect(w.queryByText("Disabled One")).toBeNull();
    expect(w.getByText("管理人格…")).toBeTruthy();

    // Selecting a persona starts a session as that persona.
    fireEvent.click(w.getByText("Ops"));
    expect(baseProps.onNewSession).toHaveBeenCalledWith("ops");

    // "管理人格…" opens the persona management surface.
    fireEvent.click(screen.getByLabelText("选择特定人格开始"));
    fireEvent.click(await screen.findByText("管理人格…"));
    expect(baseProps.onManagePersonas).toHaveBeenCalled();
  });

  it("hides Manage personas… while the launch flag is off (the default)", async () => {
    localStorage.removeItem("ocw.flag.personas");
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} />);
    await screen.findByLabelText("分组和筛选会话");
    fireEvent.click(screen.getByLabelText("选择特定人格开始"));
    const menu = (await screen.findByText("选择身份开始会话")).closest(".newsplit-menu") as HTMLElement;
    expect(within(menu).getByText("Ops")).toBeTruthy();
    expect(within(menu).queryByText("管理人格…")).toBeNull();
  });
});

// Rail top, step 3 (owner direction 2026-09-16): the identity row carries the brand mark and the
// two global tools; the big accent "new session" button became a nav row; the KDNA row says what
// it holds; connectors got a first-class row; and the empty state tells the user what to do.
describe("Rail top structure", () => {
  it("identity row: hides top-left phone button in default OSS developer_only and shows it when companion edge is ready", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    const { rerender } = render(<Sidebar {...baseProps} />);
    await screen.findByLabelText("分组和筛选会话");

    expect(screen.queryByTestId("rail-brand")).toBeNull();
    expect(screen.queryByTestId("nav-tasks")).toBeNull();
    const tools = screen.getByTestId("rail-top-tools");
    expect(within(tools).queryByLabelText("搜索")).toBeNull();
    expect(within(tools).getByLabelText("通知")).toBeTruthy();
    // Default OSS developer_only: top-left phone button is hidden (clean rail toggle + bell only).
    expect(within(tools).queryByTestId("rail-top-phone")).toBeNull();

    // When companion edge is ready, top-left phone entry becomes visible and triggers onOpenTasks.
    rerender(
      <Sidebar
        {...baseProps}
        companionEdge={{
          state: "ready",
          show_sidebar_entry: true,
          show_assistant_phone_tab: true,
          edge_mode: "sealed",
          notice: null,
        }}
      />,
    );
    fireEvent.click(within(tools).getByTestId("rail-top-phone"));
    expect(baseProps.onOpenTasks).toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("account-row"));
    fireEvent.click(within(screen.getByTestId("account-menu")).getByText("搜索"));
    expect(await screen.findByPlaceholderText("搜索会话")).toBeTruthy();

  });

  // Step 16 (D30): the bell is no longer the Inbox itself — it opens a two-row MENU (收件箱 /
  // 更新中心), because a bell in this product can mean two things and only one of them had a door.
  // The count still rides the bell, and 收件箱 still lands on the EXISTING surface (it was not
  // cloned): the test follows the same two clicks a user makes.
  it("notifications open a two-row menu: the existing Inbox surface, and the update centre", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} />);
    await screen.findByLabelText("分组和筛选会话");
    expect(screen.queryByTestId("inbox-chip")).toBeNull();
    expect(screen.queryByText("收件箱")).toBeNull();
    fireEvent.click(screen.getByTestId("account-row"));
    expect(within(screen.getByTestId("account-menu")).queryByText("收件箱")).toBeNull();
    fireEvent.click(screen.getByTestId("account-row"));
    fireEvent.click(screen.getByTestId("rail-top-notify"));
    const menu = await screen.findByTestId("notify-menu");
    expect(menu.getAttribute("role")).toBe("menu");
    // Notification popover clamps left >= 8px so narrow sidebars never clip past left window edge
    const leftPx = Number.parseFloat(menu.style.left || "0");
    expect(leftPx).toBeGreaterThanOrEqual(8);
    const rows = within(menu).getAllByRole("menuitem");
    expect(rows).toHaveLength(2);
    expect(menu.textContent).toContain("收件箱");
    expect(menu.textContent).toContain("更新中心");

    // Row 1 is the SAME Inbox the bell used to open directly.
    fireEvent.click(screen.getByTestId("notify-menu-inbox"));
    expect(baseProps.onOpenInbox).toHaveBeenCalled();
    // The menu closes itself on the way out — a row that stayed open over the fresh surface would
    // read as a click that did nothing.
    expect(screen.queryByTestId("notify-menu")).toBeNull();

    // Row 2 is the step-16 surface: where the build answers "am I up to date?".
    fireEvent.click(screen.getByTestId("rail-top-notify"));
    fireEvent.click(await screen.findByTestId("notify-menu-updates"));
    expect(baseProps.onOpenUpdateCenter).toHaveBeenCalled();
  });

  it("左栏顺序：新任务 → 项目 → 会话 → 折叠更多工具（含目标/定时/连接器/员工/活动）", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} />);
    await screen.findByLabelText("分组和筛选会话");

    const order = ["rail-new-task", "project-navigation", "recent-header", "nav-more-tools"];
    const nodes = order.map((id) => screen.getByTestId(id));
    for (let i = 1; i < nodes.length; i++) {
      expect(
        nodes[i - 1].compareDocumentPosition(nodes[i]) & Node.DOCUMENT_POSITION_FOLLOWING,
        `${order[i - 1]} 应该在 ${order[i]} 之前`,
      ).toBeTruthy();
    }
    const more = screen.getByTestId("nav-more-tools");
    expect(more.hasAttribute("open")).toBe(false);
    expect(within(more).getByTestId("nav-goals")).toBeTruthy();
    expect(within(more).getByTestId("nav-automations")).toBeTruthy();
    expect(within(more).getByTestId("nav-connectors")).toBeTruthy();
    expect(within(more).getByTestId("nav-employees")).toBeTruthy();
    expect(within(more).getByTestId("nav-audit")).toBeTruthy();
  });

  it("offers the KDNA | WORK mode switch at the rail top and keeps Super Assistant strictly in WORK mode", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} />);
    await screen.findByLabelText("分组和筛选会话");

    // The retired 「KDNA 资产」 row must be GONE: the mode switch replaced it (D12 rev).
    expect(screen.queryByTestId("nav-kdna")).toBeNull();
    expect(screen.queryByTestId("nav-kdna-insights")).toBeNull();

    const kdna = screen.getByTestId("rail-mode-kdna");
    expect(kdna.textContent).toBe("KDNA");
    expect(kdna.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(kdna);
    expect(baseProps.onModeChange).toHaveBeenCalledWith("kdna");

    const work = screen.getByTestId("rail-mode-work");
    expect(work.textContent).toBe("WORK");
    expect(work.getAttribute("aria-checked")).toBe("true");
    expect(work.getAttribute("tabindex")).toBe("0");
    expect(kdna.getAttribute("tabindex")).toBe("-1");

    const more = screen.getByTestId("nav-more-tools");
    more.setAttribute("open", "");
    const connectors = within(more).getByTestId("nav-connectors");
    expect(connectors.textContent).toContain("连接器");
    fireEvent.click(connectors);
    expect(baseProps.onOpenIntegrations).toHaveBeenCalled();

    expect(screen.getByTestId("recent-toggle").textContent).toContain("会话");
    expect(screen.getByTestId("recent-toggle").textContent).not.toContain("最近");

    expect(within(more).getByTestId("employees-zone").getAttribute("aria-label")).toBe("员工");
    const employees = within(more).getByTestId("nav-employees");
    expect(employees.textContent).toContain("员工");
    fireEvent.click(employees);
    expect(baseProps.onOpenEmployees).toHaveBeenCalled();
  });

  it("KDNA mode places judgment insights after notes and keeps the existing reader and global controls", async () => {
    stubFetch([{ match: "/v1/personas", method: "GET", json: PERSONAS }, { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } }]);
    const open = vi.fn();
    const create = vi.fn();
    const navigate = vi.fn();
    render(<Sidebar {...baseProps} mode="kdna" kdnaActiveView="reader" onOpenAssistant={vi.fn()} onCreateKdna={create} onNavigateKdna={navigate}
      onOpenKdnaAsset={open} kdnaReaderTabCount={2} kdnaPendingInsights={7}
      companionEdge={{ state: "ready", show_sidebar_entry: true, show_assistant_phone_tab: true, edge_mode: "sealed", notice: null }}
      kdnaRecent={[
        { path: "kdna-whitepaper-1.0.2.zh-CN.kdna", name: "kdna-whitepaper-1.0.2.zh-CN" },
        { path: "/w/a.kdna", name: "a.kdna" },
      ]} />);
    fireEvent.click(await screen.findByTestId("nav-kdna-create"));
    expect(create).toHaveBeenCalledOnce();
    // Raw Whitepaper filename is humanized to KDNA 白皮书, NEVER shown as raw slug
    const whitepaperBtn = screen.getByRole("button", { name: "KDNA 白皮书" });
    expect(screen.queryByText("kdna-whitepaper-1.0.2.zh-CN")).toBeNull();
    fireEvent.click(whitepaperBtn);
    expect(open).toHaveBeenCalledWith("kdna-whitepaper-1.0.2.zh-CN.kdna");
    fireEvent.click(screen.getByRole("button", { name: "a.kdna" }));
    expect(open).toHaveBeenCalledWith("/w/a.kdna");
    // Redundant 阅读标签 (nav-kdna-open-local) and Work-only rows are GONE
    for (const id of ["nav-kdna-open-local", "nav-super-assistant", "rail-new-task", "recent-header", "nav-goals", "nav-automations", "nav-connectors", "nav-employees", "nav-more-tools", "nav-kdna-domains", "kdna-more-tools", "nav-kdna-legacy-browse"]) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
    for (const id of ["rail-mode-work", "rail-top-phone", "rail-top-notify", "account-row", "nav-kdna-library", "nav-kdna-create", "nav-kdna-notes"]) {
      expect(screen.getByTestId(id)).toBeTruthy();
    }
    for (const [route, id] of [["manage", "library"], ["notes", "notes"], ["insights", "insights"]] as const) {
      const entry = screen.getByTestId(`nav-kdna-${id}`);
      expect(entry.closest("details")).toBeNull();
      fireEvent.click(entry);
      expect(navigate).toHaveBeenLastCalledWith(route);
    }
    const insights = screen.getByTestId("nav-kdna-insights");
    expect(screen.getByTestId("nav-kdna-notes").nextElementSibling).toBe(insights);
    expect(within(insights).getByLabelText("待确认 7 条")).toBeTruthy();
    // Hover remove button dismisses recent item cleanly
    const removeButtons = screen.getAllByTestId("kdna-recent-remove");
    expect(removeButtons).toHaveLength(2);
    fireEvent.click(removeButtons[1]);
    expect(screen.queryByRole("button", { name: "a.kdna" })).toBeNull();
  });

  it("the empty state names the two moves that are on screen", async () => {
    stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/settings", method: "GET", json: { nav_layout: "flat" } },
    ]);
    render(<Sidebar {...baseProps} sessions={[]} />);
    const hint = await screen.findByTestId("rail-empty-hint");
    // Step 9: the same two moves, in a sentence short enough to sit on ONE line in a 264px rail
    // (the visual gate measures the line boxes; this pins the copy itself).
    expect(hint.textContent).toContain("新任务");
    expect(hint.textContent).toContain("说明需求");
    expect(hint.textContent!.length).toBeLessThanOrEqual(20);
  });

  it("keeps the unsigned account entry and Settings without a permanent account explanation", async () => {
    stubFetch([{ match: "/v1/personas", method: "GET", json: PERSONAS }]);
    render(<Sidebar {...baseProps} />);
    const account = await screen.findByTestId("account-row");
    expect(account.textContent).toContain("本地模式");
    expect(screen.queryByTestId("account-pending-note")).toBeNull();
    expect(screen.queryByText(i18n.t("shell.accountPending"))).toBeNull();
    fireEvent.click(account);
    const menu = screen.getByTestId("account-menu");
    expect(within(menu).getByText("本地模式")).toBeTruthy();
    expect(within(menu).getByRole("button", { name: i18n.t("shell.signInOptional") })).toBeTruthy();
    fireEvent.click(within(menu).getByRole("button", { name: /设置/ }));
    expect(baseProps.onManage).toHaveBeenCalledOnce();
    expect(screen.queryByTestId("account-menu")).toBeNull();
  });

  it("keeps the signed-in identity and functional sign-out in the account menu", async () => {
    const calls = stubFetch([
      { match: "/v1/personas", method: "GET", json: PERSONAS },
      { match: "/v1/wall/status", method: "GET", json: { enabled: true, signed_in: true, email: "rohit@example.com" } },
      { match: "/v1/wall/logout", method: "POST", json: { ok: true } },
    ]);
    const changed = vi.fn(); window.addEventListener("coworker:wall-changed", changed);
    try {
      render(<Sidebar {...baseProps} />);
      await waitFor(() => expect(screen.getByTestId("account-row").textContent).toContain("Rohit"));
      expect(screen.queryByTestId("account-pending-note")).toBeNull();
      fireEvent.click(screen.getByTestId("account-row"));
      const menu = screen.getByTestId("account-menu");
      expect(within(menu).getByText("rohit@example.com")).toBeTruthy();
      fireEvent.click(within(menu).getByRole("button", { name: i18n.t("shell.signOut") }));
      await waitFor(() => expect(changed).toHaveBeenCalledWith(expect.objectContaining({ detail: { signedOut: true } })));
      expect(calls.some(call => call.method === "POST" && call.url.includes("/v1/wall/logout"))).toBe(true);
    } finally { window.removeEventListener("coworker:wall-changed", changed); }
  });
});


it.each(["flat", "grouped"])("keeps a named deletion error outside the closed menu and retains Archive (%s)", async layout => {
  stubFetch([{ match: "/v1/personas", json: PERSONAS }, { match: "/v1/settings", json: { nav_layout: layout } }]);
  const dismiss = vi.fn();
  const scroll = vi.fn();
  const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scroll });
  try {
    render(<Sidebar {...baseProps} sessionOperationError={{ sessionId: "s-cowork-1", title: "hi there", text: "Source retained; archive remains available." }} onDismissSessionOperationError={dismiss} />);
    const alert = await screen.findByTestId("session-operation-error");
    expect(alert.getAttribute("role")).toBe("alert"); expect(alert.textContent).toContain("hi there");
    expect(alert.textContent).toContain("Source retained; archive remains available.");
    expect(alert.closest('[role="menu"]')).toBeNull();
    expect(scroll).toHaveBeenCalledWith({ block: "nearest" }); expect(document.activeElement).toBe(alert);
    fireEvent.click(within(alert).getByRole("button", { name: i18n.t("common.dismiss") }));
    expect(dismiss).toHaveBeenCalledTimes(1);
    // Existing Archive is still the menu action; no second recovery mutation is invented.
    const row = screen.getAllByText("hi there").map(node => node.closest(".group")).find(node => node?.querySelector('[data-testid="row-menu"]'))!;
    fireEvent.click(row.querySelector('[data-testid="row-menu"]')!);
    fireEvent.click(screen.getByTestId("row-menu-archive"));
    expect(baseProps.onArchiveSession).toHaveBeenCalledWith("s-cowork-1", true);
    expect(baseProps.onDeleteSession).not.toHaveBeenCalled();
  } finally {
    if (original) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", original);
    else delete (HTMLElement.prototype as any).scrollIntoView;
  }
});

it.each(["flat", "grouped"] as const)("does not leak session title tooltip onto the open ⋮ row menu (%s)", async layout => {
  const longTitle = "新媒体/内容创作写作课：深度调研 + 8-12 讲课程开发（含练习册与讲师手册）";
  stubFetch([
    { match: "/v1/personas", json: PERSONAS },
    { match: "/v1/settings", json: { nav_layout: layout } },
    { match: "/v1/settings/nav-layout", method: "POST", json: { ok: true, nav_layout: layout } },
  ]);
  render(
    <Sidebar
      {...baseProps}
      sessions={[
        {
          session_id: "s-long-1",
          title: longTitle,
          workspace: "/tmp/s1",
          agent: "cowork",
          model: "m",
          mode: "interactive",
          messages: 2,
          updated_at: "2026-12-07T10:00:00Z",
        },
      ]}
    />,
  );
  if (layout === "grouped") {
    const control = await screen.findByLabelText("分组和筛选会话");
    fireEvent.click(control);
    fireEvent.click(await screen.findByText("按人格"));
    fireEvent.click(control);
    await screen.findByText("Ops");
  }
  const titleSpan = await screen.findByText(longTitle);
  const row = titleSpan.closest(".group") as HTMLElement;
  expect(row).toBeTruthy();
  // Outer row container must NOT carry title (otherwise descendant hover inherits it).
  expect(row.getAttribute("title")).toBeNull();
  // Before opening the menu, hovering the truncated title span still shows the full title.
  expect(titleSpan.getAttribute("title")).toBe(longTitle);

  fireEvent.click(row.querySelector('[data-testid="row-menu"]')!);
  const menu = await screen.findByRole("menu");
  // Menu portals into document.body with zero titled ancestor.
  expect(row.contains(menu)).toBe(false);
  expect(menu.closest("[title]")).toBeNull();
  expect(screen.getByTestId("row-menu-archive").closest("[title]")).toBeNull();
  // While open, the row title span also suppresses its tooltip so no floating title box appears.
  expect(titleSpan.getAttribute("title")).toBeNull();
});

it("shows current version in the bottom-left account menu and surfaces a red dot when an update is available", async () => {
  const { setAvailableUpdate } = await import("../updates");
  const openUpdateCenter = vi.fn();
  stubFetch([{ match: "/v1/personas", json: PERSONAS }]);
  (globalThis as any).__KDNAWORK_UPDATER__ = {
    channel: async () => ({ version: "0.1.8", channel: "stable", feed_url: "https://updates.example.test/work/latest.json" }),
  };
  try {
    setAvailableUpdate(null);
    render(<Sidebar {...baseProps} onOpenUpdateCenter={openUpdateCenter} />);

    // No update yet: no red dot on the account button
    expect(screen.queryByTestId("account-update-dot")).toBeNull();
    fireEvent.click(await screen.findByTestId("account-row"));
    const versionBtn = await screen.findByTestId("account-menu-version");
    expect(versionBtn.textContent).toContain("当前版本 0.1.8");
    expect(screen.queryByTestId("account-menu-update-badge")).toBeNull();

    // Clicking the version row opens Update Center
    fireEvent.click(versionBtn);
    expect(openUpdateCenter).toHaveBeenCalledTimes(1);

    // Announce an available update -> red dot appears on account button & badge appears inside menu
    await waitFor(() => {
      setAvailableUpdate({
        version: "0.1.9",
        channel: "stable",
        feed_url: "https://updates.example.test/work/latest.json",
      });
      expect(screen.getByTestId("account-update-dot")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("account-row"));
    expect(screen.getByTestId("account-menu-version").textContent).toContain("当前版本 0.1.8");
    expect(screen.getByTestId("account-menu-update-badge").textContent).toContain("可更新 0.1.9");

    // Clearing available update removes both red dot and badge
    await waitFor(() => {
      setAvailableUpdate(null);
      expect(screen.queryByTestId("account-update-dot")).toBeNull();
      expect(screen.queryByTestId("account-menu-update-badge")).toBeNull();
    });
  } finally {
    setAvailableUpdate(null);
    delete (globalThis as any).__KDNAWORK_UPDATER__;
  }
});
