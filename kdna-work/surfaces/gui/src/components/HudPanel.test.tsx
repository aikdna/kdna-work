// Overview HUD and the panel's docked head.
//
// Design rule: overview facts should stay visible without opening a collapsed drawer. The contract under test:
//   · the six facts the design lists are readable with NO fold opened and NO tab opened;
//   · the HUD has no folding and no editing controls — it is a fact layer, not a settings panel;
//   · the HUD and the panel's docked head state the SAME numbers, because they read the same
//     provider (`useHudFacts`) — asserted as a negative control: move the source, and BOTH move;
//   · a source that fails says so instead of rendering a confident 0.
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { RightRail } from "./RightRail";
import { HudPanel } from "./HudPanel";
import { TurnProgress } from "./TurnProgress";
import { HudFactsProvider } from "../hudFacts";
import i18n, { initI18n } from "../i18n";
import * as api from "../api";

initI18n();

vi.mock("./SpaceSection", () => ({
  SpaceSection: () => <div data-testid="space-section-stub">space scope</div>,
}));
vi.mock("./KdnaRailSection", () => ({ KdnaRailSection: () => <div data-testid="kdna-view-stub" /> }));
vi.mock("./AccessSection", () => ({ AccessSection: () => <div data-testid="access-view-stub" /> }));
vi.mock("./PdfPreview", () => ({ PdfPreview: () => <div>PDF pages</div> }));
vi.mock("../api", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("../api")),
  subagentsList: vi.fn(),
  getBackgroundTasks: vi.fn(),
  getAutomations: vi.fn(),
  getSessionEnvironment: vi.fn(),
  getInbox: vi.fn(),
  getTasks: vi.fn(),
  getChannels: vi.fn(),
  getConnectors: vi.fn(),
  getSatellites: vi.fn(),
  getMcpServers: vi.fn(),
  getArtifacts: vi.fn(),
  readArtifact: vi.fn(),
  revealArtifact: vi.fn(),
  getBrowserState: vi.fn(),
}));

const railProps = {
  active: true,
  sessionId: "S",
  sessionTitle: "写一份上线说明",
  refreshKey: 0,
  toolNames: [],
  todo: [],
  running: false,
  kdnaLoad: { state: "ready" as const, record: null },
  onToggleMaximized: () => {},
  onResizeWidth: () => {},
  onClosePanel: () => {},
};

const subagent = (id: string, state: string) => ({
  subagent_id: id,
  kind: "explore",
  goal_id: null,
  state,
  verdict: state === "COMPLETED" ? "ACCEPTED" : null,
  model: "m",
  tool_calls: 3,
  updated_at: "2026-09-21T00:00:00Z",
});

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  localStorage.clear();
  vi.mocked(api.subagentsList).mockResolvedValue([subagent("a", "RUNNING")] as any);
  vi.mocked(api.getBackgroundTasks).mockResolvedValue({
    tasks: [
      { task_id: "bg-1", command: "npm run dev", cwd: "/tmp/w", session_id: "S", started_at: 1, status: "running", exit_code: null },
      { task_id: "bg-2", command: "pytest -q", cwd: "/tmp/w", session_id: "S", started_at: 2, status: "exited", exit_code: 0 },
    ],
    unscoped: 0,
  } as any);
  vi.mocked(api.getAutomations).mockResolvedValue([
    {
      id: "au1", title: "每日总结", instructions: "", schedule: "每天", workspace: "/tmp/w",
      agent: "cowork", enabled: true, next_run: Math.floor(Date.now() / 1000) + 600,
      last_run: null, last_status: null, run_count: 0, notify_on_completion: false, always_allowed: [],
    },
  ] as any);
  vi.mocked(api.getSessionEnvironment).mockResolvedValue({
    available: true, path: "/tmp/w", is_repo: true, branch: "main", detached: false,
    changed: 2, insertions: 12, deletions: 3, untracked: 1, upstream: "origin/main", ahead: 1, behind: 0,
  } as any);
  vi.mocked(api.getInbox).mockResolvedValue([
    { id: "i1", state: "pending", session_id: "S", kind: "approval" },
    { id: "i2", state: "resolved", session_id: "S", kind: "approval" },
  ] as any);
  vi.mocked(api.getTasks).mockResolvedValue({
    tasks: [], counts: { queued: 1, failed: 0 }, pending: [], running: [],
  } as any);
  vi.mocked(api.getChannels).mockResolvedValue({ channels: [{ connected: true }, { connected: false }], unsupported: [] } as any);
  vi.mocked(api.getConnectors).mockResolvedValue([{ connected: true }, { connected: true }] as any);
  vi.mocked(api.getSatellites).mockResolvedValue([
    { id: "slides-tool", name: "Slides Tool", present: true, mounted: true, status: "connected" },
    { id: "video-tool", name: "Video Tool", present: true, mounted: false, status: "available" },
  ] as any);
  vi.mocked(api.getMcpServers).mockResolvedValue([{ status: "connected" }, { status: "configured" }] as any);
  vi.mocked(api.getArtifacts).mockResolvedValue([
    { name: "报告.md", path: "报告.md", kind: "markdown", size: 10, modified_at: 0 },
  ] as any);
  vi.mocked(api.readArtifact).mockResolvedValue({ ok: true, path: "", kind: "folder", entries: [] } as any);
  vi.mocked(api.revealArtifact).mockResolvedValue({ ok: true } as any);
  vi.mocked(api.getBrowserState).mockResolvedValue({
    open: false, url: "", title: "", status: "closed", last_action: "", last_result: "",
    last_error: "", screenshot_data_url: "", updated_at: null, controls: [],
  } as any);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const handlers = { onClose: () => {}, onOpenPanel: () => {}, onOpenInbox: () => {}, onOpenIntegrations: () => {} };

// The real shape: the provider wraps BOTH readers, exactly as App wires them.
const harness = (extra: Partial<typeof handlers> = {}) => (
  <HudFactsProvider sessionId="S" enabled intervalMs={0}>
    <HudPanel {...handlers} {...extra} />
    <RightRail {...(railProps as any)} />
  </HudFactsProvider>
);

const factText = (id: string) => screen.getByTestId(`hud-fact-${id}`).textContent || "";

function EscapeHarness({ visible = true, onClose = () => {} }: { visible?: boolean; onClose?: () => void }) {
  const [open, setOpen] = useState(false);
  return <HudFactsProvider sessionId="S" enabled intervalMs={0}>
    <div className="main-chat" data-testid="hud-conversation">
      <header><button data-testid="hud-toggle" aria-expanded={open} onClick={event => {
        event.currentTarget.focus(); setOpen(true);
      }}>概览入口</button></header>
      <div className="main-chat-body"><textarea aria-label="会话草稿" defaultValue="未发送的文字" />
        <HudPanel {...handlers} visible={open && visible} onClose={() => { onClose(); setOpen(false); }} />
      </div>
    </div>
    <aside><button>浏览区操作</button></aside>
  </HudFactsProvider>;
}

function escapeGeometry(width = 1000) {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function(this: HTMLElement) {
    const measured = this.classList.contains("main-chat") ? width : 320;
    return { x: 0, y: 0, top: 0, left: 0, right: measured, bottom: 100, width: measured, height: 100, toJSON() {} } as DOMRect;
  });
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockImplementation(function(this: HTMLElement) {
    return (this.closest("[hidden]") ? [] : [this.getBoundingClientRect()]) as unknown as DOMRectList;
  });
}

describe("overview Escape ownership", () => {
  it.each(["header", "conversation", "panel", "document"] as const)("closes the wide overview from %s and restores its trigger without losing a draft", async origin => {
    escapeGeometry(); const onClose = vi.fn(); render(<EscapeHarness onClose={onClose} />);
    const trigger = screen.getByTestId("hud-toggle"); fireEvent.click(trigger);
    await waitFor(() => expect(factText("pending")).toBe("1 条"));
    const panel = screen.getByTestId("hud-panel"), draft = screen.getByRole("textbox");
    fireEvent.change(draft, { target: { value: "Esc 后仍留在原会话的草稿" } });
    const target = origin === "header" ? trigger : origin === "panel" ? screen.getByTestId("hud-door-inbox") : draft;
    target.focus();
    if (origin === "document") (document.activeElement as HTMLElement).blur();
    fireEvent.keyDown(origin === "document" ? document : target, { key: "Escape" });
    expect(panel.hidden).toBe(true); expect(onClose).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(trigger);
    expect(draft).toHaveProperty("value", "Esc 后仍留在原会话的草稿");
  });

  it("yields to a menu or dialog even when it closes before the document bubble handler", async () => {
    escapeGeometry(); const onClose = vi.fn(); let child: HTMLElement | null = null;
    const removeChild = (event: KeyboardEvent) => { if (event.key === "Escape") child?.remove(); };
    document.addEventListener("keydown", removeChild);
    try {
      render(<EscapeHarness onClose={onClose} />); fireEvent.click(screen.getByTestId("hud-toggle"));
      await waitFor(() => expect(factText("pending")).toBe("1 条"));
      const panel = screen.getByTestId("hud-panel");
      for (const role of ["menu", "dialog", "listbox"]) {
        child = document.createElement("div"); child.setAttribute("role", role); document.body.append(child);
        fireEvent.keyDown(document, { key: "Escape" });
        expect(child.isConnected).toBe(false); expect(panel.hidden).toBe(false);
      }
      expect(onClose).not.toHaveBeenCalled();
      child = document.createElement("div"); child.setAttribute("role", "menu"); child.hidden = true; document.body.append(child);
      fireEvent.keyDown(document, { key: "Escape" });
      expect(panel.hidden).toBe(true); expect(onClose).toHaveBeenCalledTimes(1);
    } finally { child?.remove(); document.removeEventListener("keydown", removeChild); }
  });

  it("ignores handled, composing, right-view focus, inert and hidden Escape without stealing focus", async () => {
    escapeGeometry(); const onClose = vi.fn(); const view = render(<EscapeHarness onClose={onClose} />);
    fireEvent.click(screen.getByTestId("hud-toggle"));
    await waitFor(() => expect(factText("pending")).toBe("1 条"));
    const handled = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }); handled.preventDefault();
    fireEvent(document, handled);
    const composing = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true, isComposing: true });
    fireEvent(document, composing); expect(composing.defaultPrevented).toBe(false);
    const browser = screen.getByRole("button", { name: "浏览区操作" }); browser.focus();
    for (const target of [browser, document]) {
      const foreign = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
      fireEvent(target, foreign); expect(foreign.defaultPrevented).toBe(false);
    }
    const conversation = screen.getByTestId("hud-conversation"); conversation.inert = true;
    fireEvent.keyDown(screen.getByTestId("hud-toggle"), { key: "Escape" }); conversation.inert = false;
    conversation.style.display = "none";
    fireEvent.keyDown(screen.getByTestId("hud-toggle"), { key: "Escape" }); conversation.style.display = "";
    expect(screen.getByTestId("hud-panel").hidden).toBe(false);
    view.rerender(<EscapeHarness visible={false} onClose={onClose} />);
    const hidden = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    fireEvent(document, hidden); expect(hidden.defaultPrevented).toBe(false);
    expect(onClose).not.toHaveBeenCalled(); expect(document.activeElement).toBe(browser);
  });

  it("keeps narrow Escape and restoration owned by the shared dialog", async () => {
    escapeGeometry(600); const onClose = vi.fn(); render(<EscapeHarness onClose={onClose} />);
    const trigger = screen.getByTestId("hud-toggle"); fireEvent.click(trigger);
    await waitFor(() => expect(screen.getByTestId("hud-panel").getAttribute("aria-modal")).toBe("true"));
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1); expect(screen.getByTestId("hud-panel").hidden).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });
});

describe("右上角概览浮层", () => {
  // ── 对抗审计 R5-a：一个坏源**只许**弄脏自己那一行 ─────────────────────────────────────────
  // 六个源逐个注入失败（拒绝 / 500 / 非法 JSON 都走同一条 rejection 路径），每一步都断言：
  //   ① 失败那一行写"读取失败"；② 其余五个事实**逐字不变**；③ 卡片**不是空的**。
  // 旧实现在这组用例上会整卡清零（见证据里的负向对照）。
  // `rows` 是该源真实供数的**全部行**（environment 一条源供三行：工作区/变更/远端——它们一起
  // 变"读不到"是正确行为，不是连坐）。
  const SIX: { source: string; break: () => void; rows: string[] }[] = [
    { source: "subagents", rows: ["subagents"], break: () => vi.mocked(api.subagentsList).mockRejectedValue(new Error("HTTP 500")) },
    { source: "background", rows: ["background"], break: () => vi.mocked(api.getBackgroundTasks).mockRejectedValue(new Error("timeout")) },
    { source: "automations", rows: ["automation"], break: () => vi.mocked(api.getAutomations).mockRejectedValue(new SyntaxError("Unexpected token < in JSON")) },
    { source: "environment", rows: ["workspace", "changes", "remote"], break: () => vi.mocked(api.getSessionEnvironment).mockRejectedValue(new Error("HTTP 500")) },
    { source: "inbox", rows: ["pending"], break: () => vi.mocked(api.getInbox).mockRejectedValue(new Error("HTTP 500")) },
    { source: "tasks", rows: ["queued", "failed"], break: () => vi.mocked(api.getTasks).mockRejectedValue(new Error("HTTP 500")) },
  ];

  for (const c of SIX) {
    it(`坏源隔离：${c.source} 挂掉时，只有它自己那几行说读不到，其余各条逐字不变`, async () => {
      // 1) Healthy baseline — the exact strings the other rows must keep.
      const first = render(harness());
      await waitFor(() => expect(factText("pending")).toBe("1 条"));
      const healthy: Record<string, string> = {};
      // **C2（2026-09-27）**：读得到时 HUD **没有** `subagents` 那一行（事实的家＝内容区本轮行）
      // ⇒ 这一组循环里不再读它；它只在**读不到**时出现（下一行的 `waitFor` 已经钉住）。
      expect(screen.queryByTestId("hud-row-subagents")).toBeNull();
      for (const id of [
        "background",
        "automation",
        "workspace",
        "changes",
        "remote",
        "pending",
        "queued",
        "failed",
      ]) {
        healthy[id] = factText(id);
      }
      first.unmount();

      // 2) Same tree, ONE source broken.
      c.break();
      render(harness());
      await waitFor(() => expect(factText(c.rows[0])).toBe("读取失败"));

      for (const id of ["background", "automation", "workspace", "changes", "remote", "pending", "queued", "failed"]) {
        if (c.rows.includes(id)) continue;
        expect(factText(id), `${id} must not change when ${c.source} dies`).toBe(healthy[id]);
      }
      // The six required facts are still all readable…
      for (const id of ["background", "automation", "workspace", "changes", "pending"]) {
        expect(factText(id).trim().length).toBeGreaterThan(0);
      }
      // **坏源隔离契约仍在**：坏的是 subagents 时，那一行**在**（说"读取失败"）；
      // 坏的是别的源时，subagents 那一行**仍然不在**（读得到 ⇒ 无行）。
      if (c.source === "subagents") expect(factText("subagents")).toBe("读取失败");
      else expect(screen.queryByTestId("hud-row-subagents")).toBeNull();
      // …and the card says HOW MANY of its sources are unread (1 here, or 3 rows for environment).
      expect(screen.getByTestId("hud-unreadable-count")).toBeTruthy();
    });
  }

  it("对抗审计 R5-a 同族：一个源「成功」但形状不对（undefined）也不许拖垮整张卡", async () => {
    // 这正是审计注入 500 时的真实形状：helper 不看 res.ok ⇒ 错误体也算"成功" ⇒ `.items` 是
    // undefined ⇒ 事实层 `.filter` 抛异常。修好后：只有那一行写"读取失败"，其余照常。
    vi.mocked(api.getInbox).mockResolvedValue(undefined as any);
    render(harness());
    await waitFor(() => expect(factText("pending")).toBe("读取失败"));
    // **C2**：子代理那件事的家是内容区本轮行 ⇒ 读得到时 HUD 不出这一行（坏源隔离只在"读不到"时现身）
    expect(screen.queryByTestId("hud-row-subagents")).toBeNull();
    expect(factText("background")).toBe("1 个运行中");
    expect(factText("workspace")).toContain("main");
  });

  it("对抗审计 R5-a 第三形态：available:false 读作「未知」，不是「非 git 仓库」", async () => {
    vi.mocked(api.getSessionEnvironment).mockResolvedValue({
      available: false,
      reason: "no workspace bound to this session",
    } as any);
    render(harness());
    await waitFor(() => expect(factText("workspace")).toBe("未知（本会话没有可用工作区）"));
    expect(factText("workspace")).not.toContain("非 git 仓库");
    expect(factText("changes")).toBe("未知（本会话没有可用工作区）");
  });

  it("对抗审计 R5-c：要重新登录的渠道不算「已连接」", async () => {
    vi.mocked(api.getChannels).mockResolvedValue({
      channels: [
        { connected: true, status: "connected" },
        { connected: true, status: "needs_reauth" },
      ],
      unsupported: [],
    } as any);
    render(harness());
    await waitFor(() => expect(factText("channels")).toBe("1 已连接"));
  });

  it("默认即读：不展开任何折叠、不开任何 tab 就能读到设计里列的六个事实", async () => {
    render(harness());
    await waitFor(() => expect(factText("background")).toContain("1"));

    // **C2**：HUD 不再列子代理那一行（它的家在内容区本轮行）；其余事实仍逐条非空。
    expect(screen.queryByTestId("hud-row-subagents")).toBeNull();
    expect(factText("background")).toContain("1");
    expect(factText("automation")).toMatch(/\d{2}:\d{2}/);
    expect(factText("workspace")).toContain("w");
    expect(factText("workspace")).toContain("main");
    expect(factText("changes")).toContain("+12");
    expect(factText("changes")).toContain("−3");
    expect(factText("pending")).toContain("1");

    // Nothing in the HUD was folded to read them: the card has no disclosure control at all.
    const panel = screen.getByTestId("hud-panel");
    expect(panel.querySelectorAll("[aria-expanded]").length).toBe(0);
    // And it is a fact layer, not a second settings surface: no inputs of any kind.
    expect(panel.querySelectorAll("input, textarea, select").length).toBe(0);
    // The background command lines are facts too — one row per task.
    expect(within(panel).getByTestId("hud-proc-bg-1").textContent).toContain("npm run dev");
  });

  it("同源负向对照：源移动时卡片跟着走，且全树只有一个读者", async () => {
    render(harness());
    await waitFor(() => expect(factText("background")).toContain("1"));

    // The one source moves (a second background task appears) and the card follows it.
    // （**C2**：子代理那一行已不在 HUD；源移动的"卡片跟着走"性质改用**仍在**的那一行来钉。）
    vi.mocked(api.getBackgroundTasks).mockResolvedValue({
      tasks: [
        { task_id: "bg-1", command: "npm run dev", cwd: "/tmp/w", session_id: "S", started_at: 1, status: "running", exit_code: null },
        { task_id: "bg-2", command: "npm run watch", cwd: "/tmp/w", session_id: "S", started_at: 2, status: "running", exit_code: null },
      ],
      unscoped: 0,
    } as any);
    await act(async () => {
      window.dispatchEvent(new Event("coworker:goals-changed"));
    });
    await waitFor(() => expect(factText("background")).toContain("2"));
    expect(screen.queryByTestId("hud-row-subagents")).toBeNull();   // 子代理仍不出现在 HUD

    // 17n pinned "exactly ONE consumer of `useHudFacts()`". B2 (Owner R15) deliberately adds a
    // SECOND RENDERER of the same facts — the top strip's standing head — so that count is no
    // longer the property that matters; keeping it would forbid the Owner's own decision. What
    // must hold instead, and is what this now pins:
    //   · every reader goes through the ONE hook (no reader builds its own fetch+derive path);
    //   · the label/value derivation lives in exactly ONE module, so two renderers cannot drift.
    // 判据改动登记（B2，2026-09-21）：**覆盖度替代**——"读者计数 = 1" → "读者只能是走同一 hook 的
    // 渲染器集合，且事实推导只有一处"。代价：以后新增一个渲染器要显式加进白名单（这正是想要的：
    // 新读者必须是有意为之）。补偿：新增"推导只在一处"的结构断言，直接钉住原判据真正想防的事。
    const consumers: string[] = [];
    const deriveSites: string[] = [];
    const walk = (dir: string) => {
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        const p = resolve(dir, entry.name);
        if (entry.isDirectory()) walk(p);
        else if (/\.(tsx|ts)$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)) {
          const src = readFileSync(p, "utf8");
          const rel = p.split("/src/")[1];
          // Count USES, not the declaration in hudFacts.tsx and not the import line.
          const uses = [...src.matchAll(/useHudFacts\(\)/g)].length;
          const declared = p.endsWith("hudFacts.tsx");
          if (uses && !declared) consumers.push(rel);
          // A fact row is constructed by giving it an id; that happens in ONE module only.
          if (/id: "(pending|background|changes)"/.test(src)) deriveSites.push(rel);
        }
      }
    };
    walk(resolve(__dirname, ".."));
    expect(consumers.sort()).toEqual(["components/HudPanel.tsx"]);
    expect(deriveSites).toEqual(["hudRows.ts"]);
  });

  it("一个源读不到时说实话，而不是渲染一个自信的 0", async () => {
    vi.mocked(api.getInbox).mockRejectedValue(new Error("HTTP 500"));
    render(harness());
    await waitFor(() => expect(factText("pending")).toBe("读取失败"));
    // The other groups are unaffected — one dead endpoint does not blank the card.
    expect(factText("background")).toContain("1");
  });

  it("每个门都真的去它该去的地方，且关闭键只关这张卡", async () => {
    const onClose = vi.fn();
    const onOpenInbox = vi.fn();
    const onOpenIntegrations = vi.fn();
    const onOpenPanel = vi.fn();
    render(harness({ onClose, onOpenInbox, onOpenIntegrations, onOpenPanel }));
    await waitFor(() => expect(factText("background")).toContain("1"));

    fireEvent.click(screen.getByTestId("hud-door-inbox"));
    expect(onOpenInbox).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("hud-door-integrations"));
    expect(onOpenIntegrations).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("hud-door-running"));
    expect(onOpenPanel).toHaveBeenCalledWith("review");
    fireEvent.click(screen.getByTestId("hud-close"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

// 阶段 17n (2026-09-21) — 「概览不进栏」。
//
// 17m put the three numbers (待审 / 运行中 / 产物) into a permanent head ON the panel, sharing the
// HUD's provider so the two could not disagree about a count. The owner looked at it and said the
// duplication itself is the problem: with a standing overview card, the rail should be the work
// surface and nothing else. So the head is DELETED — and that is only honest if two things hold:
//
//   ① the panel states no status at all (no docked head, no status row, no overview section);
//   ② every fact that head used to state still has exactly ONE readable home — the card.
//
// The falsification direction is what makes ① worth asserting: putting a status row back into the
// rail must turn something red, and ① counts elements rather than trusting a testid name.
describe("17n：状态不在右栏里（停靠头已删除）", () => {
  it("右栏渲染零条状态行——概览/停靠头/三个数字一个都不在", async () => {
    render(harness());
    await waitFor(() => expect(factText("pending")).toBe("1 条"));
    const aside = document.querySelector(".right-rail")!;
    // Nothing of the retired head survives: not the section, not the counts, not the identity
    // line, not the progress line. (`rail-dock*` was the whole family.)
    expect(aside.querySelectorAll('[data-testid^="rail-dock"]').length).toBe(0);
    expect(aside.querySelectorAll(".rail-dock").length).toBe(0);
    expect(screen.queryByTestId("rail-home-overview")).toBeNull();
    expect(screen.queryByTestId("rail-home-progress")).toBeNull();
    expect(screen.queryByTestId("rail-home")).toBeNull();
    // The facts themselves are still on screen — in the card, which is the point of MOVING them
    // rather than dropping them.
    expect(factText("pending")).toBe("1 条");
    expect(factText("background")).toContain("1");
  });

  it("把停靠头塞回右栏必须红：面板自己不发请求、也不编数字", async () => {
    // The falsification for "each surface fetches and derives on its own". With no provider around
    // it the panel must ask for nothing: the numbers it USED to state (and used to mis-state as a
    // confident 0 when one source died — audit R5-a) are not this panel's business any more.
    render(<RightRail {...(railProps as any)} />);
    await screen.findByTestId("rail-tabbar");
    const aside = document.querySelector(".right-rail")!;
    expect(aside.querySelectorAll('[data-testid^="rail-dock"]').length).toBe(0);
    expect(vi.mocked(api.subagentsList)).not.toHaveBeenCalled();
    expect(vi.mocked(api.getBackgroundTasks)).not.toHaveBeenCalled();
    expect(vi.mocked(api.getInbox)).not.toHaveBeenCalled();
    expect(vi.mocked(api.getAutomations)).not.toHaveBeenCalled();
  });

  it("能力不减：停靠头原来的每一个落点都还有别的可见路径", async () => {
    // 17n is a DEDUPLICATION, not a removal of reach (acceptance: "去重只许减重复，不许减能力").
    // The head offered 待审→收件箱, 运行中→(no door), 产物→成果, 身份(会话名·空间), 进度.
    // Each one is asserted here through the surface that still owns it.
    render(harness());
    await waitFor(() => expect(factText("pending")).toBe("1 条"));
    // 待审 → the card's own door goes to the inbox (the panel's copy is gone, the door is not).
    expect(screen.getByTestId("hud-door-inbox")).toBeTruthy();
    // 运行中 → the card's run-record door opens 审查, which owns the records.
    expect(screen.getByTestId("hud-door-running")).toBeTruthy();
    // Owner §8.10 removes repeated file counts. The task-files tab must still reach
    // the actual file and open its own session's bytes, rather than merely retain a label.
    const filesTab = await screen.findByTestId("rail-tab-artifacts");
    expect(filesTab.textContent).toBe(i18n.t("rail.taskFiles"));
    expect(screen.queryByTestId("rail-tab-artifacts-count")).toBeNull();
    fireEvent.click(filesTab);
    const file = await screen.findByTestId("artifact-row");
    expect(file.textContent).toContain("报告.md");
    expect(file.getAttribute("data-artifact-path")).toBe("报告.md");
    expect(file).toHaveProperty("disabled", false);
    fireEvent.click(file);
    await waitFor(() => expect(api.readArtifact).toHaveBeenCalledWith("S", "报告.md"));
    expect(screen.getByTestId("rail-tab-file").textContent).toContain("报告.md");
  });

  it("对抗审计 R5-d：后台读按会话过滤，并把无法归属的活动任务如实说出来", async () => {
    vi.mocked(api.getBackgroundTasks).mockResolvedValue({
      tasks: [
        { task_id: "bg-1", command: "npm run dev", cwd: "/tmp/w", session_id: "S", started_at: 1, status: "running", exit_code: null },
      ],
      unscoped: 2,
    } as any);
    render(harness());
    // The read is scoped to THIS conversation (the server filters; the client must ask).
    await waitFor(() => expect(vi.mocked(api.getBackgroundTasks)).toHaveBeenCalledWith("S"));
    expect(factText("background")).toBe("1 个运行中");
    expect(screen.getByTestId("hud-row-background").textContent).toContain("本会话");
    expect(screen.getByTestId("hud-row-background").textContent).toContain("另有 2 条");
  });
});


it("canonical assistant results do not inflate global attention, ordinary notices still count", async () => {
  vi.mocked(api.getInbox).mockResolvedValue([
    {id:"result1",kind:"notification",state:"pending",session_navigation:"task",assistant_task:{task_id:"one"},assistant_task_result:true},
    {id:"result2",kind:"notification",state:"pending",session_navigation:"task",assistant_task:{task_id:"two"},assistant_task_result:true},
    {id:"ordinary",kind:"notification",state:"pending"},
    {id:"approval",kind:"approval",state:"pending"},
    {id:"question",kind:"question",state:"pending",data:{assistant_task_result:true}},
  ] as any);
  render(harness());
  await waitFor(() => expect(factText("pending")).toBe("3 条"));
});
it("wall change clears global attention and rejects an older response", async () => {
  let finish!:(rows:api.InboxItem[])=>void;
  vi.mocked(api.getInbox).mockReturnValue(new Promise(resolve=>{finish=resolve;}));
  render(harness());
  fireEvent(window,new Event(api.WALL_CHANGED));
  await act(async()=>finish([{id:"old",state:"pending",kind:"approval"}] as api.InboxItem[]));
  expect(factText("pending")).not.toBe("1 条");
});

it("an Inbox event arriving during refresh is read after the current snapshot",async()=>{
 let finish!:(rows:api.InboxItem[])=>void;
 vi.mocked(api.getInbox).mockReturnValueOnce(new Promise(resolve=>{finish=resolve;})).mockResolvedValue([]);
 render(harness());fireEvent(window,new Event(api.INBOX_CHANGED));
 await act(async()=>finish([{id:"old",state:"pending",kind:"approval"}] as api.InboxItem[]));
await waitFor(()=>expect(api.getInbox).toHaveBeenCalledTimes(2));
await waitFor(()=>expect(factText("pending")).not.toBe("1 条"));
});

// ── HUD 去重 · C2 ──────────────────────────────────────────────────────────────────────────
//
// HUD 的「子智能体」那一行与内容区本轮行的 `progress.subagents` 展示的是同一组事实（单一来源原则）：
//   · **读得到 ⇒ HUD 不出这一行**——事实的家＝内容区本轮行；
//   · **读不到 ⇒ HUD 仍有一行「读取失败」**——这是 HUD 既有的**坏源隔离契约**（每条源都要能被
//     看见"读不到"）；去掉的是**重复的事实**，不是**源的可见性**。
// 两条负向把这条口径钉死：
//   ① 读得到时 HUD 上再出现这一行 ⇒ 红（那就是"同一件事写两遍"）；
//   ② 把**保留的那一处**（内容区本轮行）也去掉 ⇒ 红（去重只许减重复，不许减信息）。
describe("HUD 去重 C2：子代理只有一个家＝内容区本轮行", () => {
  it("读得到 ⇒ HUD 没有子代理那一行（源仍被读、仍被数）", async () => {
    render(harness());
    await waitFor(() => expect(factText("background")).toContain("1"));
    // 负向①的判据：读得到时 HUD 上不得有这一行的行、值两件。
    expect(screen.queryByTestId("hud-row-subagents")).toBeNull();
    expect(screen.queryByTestId("hud-fact-subagents")).toBeNull();
    // 去重不是"不再读源"：源照读，只是不与内容区争着写这条事实。
    expect(vi.mocked(api.subagentsList)).toHaveBeenCalled();
  });

  it("保留的那一处仍在：内容区本轮行读到同一事实（负向②：把保留处也去掉 ⇒ 红）", async () => {
    render(harness());
    await waitFor(() => expect(factText("background")).toContain("1"));
    // 同一个 provider 还在，事实的家——内容区本轮行——必须真的把它读出来。
    render(<TurnProgress todo={[]} running={false} subagents={2} />);
    const line = screen.getByTestId("turn-progress").textContent || "";
    expect(line).toContain(i18n.t("progress.subagents", { count: 2 }));
    // 而 HUD 那边依旧没有这一行：两处并存才是"写两遍"。
    expect(screen.queryByTestId("hud-row-subagents")).toBeNull();
  });

  it("读不到 ⇒ HUD 仍有「读取失败」行（坏源隔离契约），并计入读不到源数", async () => {
    vi.mocked(api.subagentsList).mockRejectedValue(new Error("HTTP 500"));
    render(harness());
    await waitFor(() => expect(factText("subagents")).toBe("读取失败"));
    // 去掉的是重复的**事实**，不是**源的可见性**：这条源读不到时，HUD 必须说出来。
    expect(screen.getByTestId("hud-row-subagents")).toBeTruthy();
    expect(screen.getByTestId("hud-unreadable-count").textContent).toBe(
      i18n.t("hud.someUnreadable", { count: 1 }),
    );
  });
});
