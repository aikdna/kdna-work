import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "./i18n";
import { zh } from "./locales/zh";
import { en } from "./locales/en";
import { addTurnUsage, applySessionLimits, applyTurnRouting, emptyUsage } from "./usage";
import { describeCapability } from "./api/routingAndLimits";
import { itemsFromMessages } from "./itemsFromMessages";
import { MemoryPreferencesView, type MemoryPreferencesApi } from "./components/MemoryPreferencesView";
import { Transcript } from "./components/Transcript";
import { SettingsView } from "./components/SettingsView";
import { RightRail } from "./components/RightRail";
import { TasksView } from "./components/TasksView";
import { TaskDetailView } from "./components/TaskDetailView";
import type { MemoryConsolidationProposal } from "./api/memoryConsolidation";

vi.mock("./components/AccessSection", () => ({
  AccessSection: () => <div data-testid="access-section-preserved">AccessSection</div>,
}));

initI18n();

beforeEach(async () => {
  await i18n.changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function leafKeys(obj: unknown, prefix = ""): string[] {
  const out: string[] = [];
  if (obj && typeof obj === "object" && !Array.isArray(obj)) {
    for (const [k, v] of Object.entries(obj as Record<string, unknown>)) {
      const path = prefix ? `${prefix}.${k}` : k;
      if (v && typeof v === "object" && !Array.isArray(v)) out.push(...leafKeys(v, path));
      else out.push(path);
    }
  }
  return out.sort();
}

describe("Wave E frontend integration contracts", () => {
  it("keeps zh.ts and en.ts 1:1 symmetric across all 8 Wave E locale namespaces", () => {
    const namespaces = [
      "memoryConsolidation",
      "turnAttribution",
      "dualRouting",
      "costMeter",
      "turnChanges",
      "worktree",
      "mobilePairing",
      "taskDetail",
    ] as const;
    for (const ns of namespaces) {
      const zhKeys = leafKeys((zh as Record<string, unknown>)[ns], ns);
      const enKeys = leafKeys((en as Record<string, unknown>)[ns], ns);
      expect(zhKeys.length, `${ns} must not be empty`).toBeGreaterThan(0);
      expect(zhKeys, `${ns} zh/en key mismatch`).toEqual(enKeys);
    }
  });

  it("Pillar E1: mounts MemoryConsolidationCard between memory-card and memory-personal-section and refreshes on accept", async () => {
    const getPersonalPreferences = vi.fn(async () => [{ one_sentence: "先给结论" }]);
    const getBoundedMemory = vi.fn(async (kind: "user_profile" | "agent_notes") => ({
      kind,
      entries: [],
      entry_count: 0,
      chars: 0,
      char_limit: kind === "user_profile" ? 1375 : 2200,
      remaining: kind === "user_profile" ? 1375 : 2200,
      full: false,
    }));
    const api: Partial<MemoryPreferencesApi> = {
      getMemorySettings: vi.fn(async () => ({ memory_enabled: true, memory_over_tripwire: false })),
      setMemoryEnabled: vi.fn(async (enabled) => ({ ok: true, memory_enabled: enabled })),
      getPersonalPreferences,
      savePersonalPreference: vi.fn(async () => ({ ok: true })),
      forgetPersonalPreference: vi.fn(async () => ({ ok: true })),
      getBoundedMemory,
      addBoundedMemory: vi.fn(async () => ({ ok: true })),
      replaceBoundedMemory: vi.fn(async () => ({ ok: true })),
      mergeBoundedMemory: vi.fn(async () => ({ ok: true })),
      forgetBoundedMemory: vi.fn(async () => ({ ok: true })),
      getAutoOrganizeStatus: vi.fn(async () => ({ enabled: false })),
      setAutoOrganizeEnabled: vi.fn(async (enabled) => ({ ok: true, enabled })),
    };
    const proposal: MemoryConsolidationProposal = {
      proposal_id: "prop-e1",
      kind: "new_habit",
      status: "pending",
      statement: "表格数字保留两位小数",
      target: "personal_asset",
    };
    const acceptProposal = vi.fn(async () => ({ ok: true, proposal_id: "prop-e1", status: "accepted", target: "personal_asset" as const }));

    const { container } = render(
      <MemoryPreferencesView
        api={api}
        consolidationApi={{
          listProposals: vi.fn(async () => ({ ok: true, proposals: [proposal] })),
          acceptProposal,
          dismissProposal: vi.fn(async () => ({ ok: true })),
        }}
      />,
    );

    const card = await screen.findByTestId("memory-consolidation-card");
    const master = screen.getByTestId("memory-card");
    const personal = screen.getByTestId("memory-personal-section");
    expect(master.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card.compareDocumentPosition(personal) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    const beforeCalls = getPersonalPreferences.mock.calls.length;
    fireEvent.click(screen.getByTestId("consolidation-accept-prop-e1"));
    await waitFor(() => expect(acceptProposal).toHaveBeenCalledWith("prop-e1", expect.objectContaining({ confirmed_by_user: true })));
    await waitFor(() => expect(getPersonalPreferences.mock.calls.length).toBeGreaterThan(beforeCalls));

    const text = (container.textContent || "").toLowerCase();
    for (const jargon of ["kdna:me:preferences", "bounded_memory", "user_profile.md", "agent_notes.md", "tripwire", "axiom"]) {
      expect(text).not.toContain(jargon);
    }
  });

  it("Pillar E1 & E3: Transcript keeps JudgmentChip, adds turn-attribution-bar with correct callback and turn-changes-bar", () => {
    const onOpenJudgment = vi.fn();
    const onCorrectJudgment = vi.fn();
    const onCompareChanges = vi.fn();

    render(
      <Transcript
        items={[
          { kind: "user", text: "请按规范审阅并修改" },
          {
            kind: "assistant",
            text: "已完成审阅并更新文件。",
            kdna: {
              asset_id: "asset:work:review",
              title: "评审规范",
              version: "1.3.0",
              judgment_ids: ["j1", "j2"],
              selection_mode: "selected",
            },
          },
          { kind: "user", text: "随便聊聊" },
          { kind: "assistant", text: "好的，没有问题。" },
        ]}
        onApprove={vi.fn()}
        onOpenJudgment={onOpenJudgment}
        onCorrectJudgment={onCorrectJudgment}
        checkpointsByTurn={{ 1: { turn_checkpoint_id: "cp-turn-1", file_count: 3, restorable: true } }}
        onCompareChanges={onCompareChanges}
      />,
    );

    const process = screen.getByTestId("completed-turn-process");
    fireEvent.click(process.querySelector("summary")!);
    fireEvent.click(screen.getByTestId("turn-process-sources").querySelector("summary")!);
    expect(screen.getAllByTestId("message-kdna")).toHaveLength(1);
    // Bottom single-line attribution bar only on judged turn
    const bars = screen.getAllByTestId("turn-attribution-bar");
    expect(bars).toHaveLength(1);
    expect(bars[0].textContent).toContain("评审规范");
    expect(bars[0].textContent).toContain("v1.3.0");
    expect(bars[0].textContent).toContain("2 条判断");

    fireEvent.click(screen.getByTestId("turn-attribution-open"));
    expect(onOpenJudgment).toHaveBeenCalledWith(expect.objectContaining({
      asset_id: "asset:work:review", version: "1.3.0", judgment_ids: ["j1", "j2"],
    }));

    fireEvent.click(screen.getByTestId("turn-attribution-correct"));
    expect(onCorrectJudgment).toHaveBeenCalledWith(
      expect.objectContaining({
        turnIndex: 1,
        kdna: expect.objectContaining({
          asset_id: "asset:work:review",
          version: "1.3.0",
          judgment_ids: ["j1", "j2"],
        }),
      }),
    );

    // Pillar E3 Compare / Restore remains tied to the first turn's exact checkpoint.
    expect(screen.queryByTestId("turn-changes-bar")).toBeNull();
    fireEvent.click(screen.getByText("文件变更", { exact: true }).closest("summary")!);
    expect(screen.getAllByTestId("turn-changes-bar")).toHaveLength(1);
    expect(screen.getByTestId("turn-changes-compare").textContent).toContain("3");
    fireEvent.click(screen.getByTestId("turn-changes-compare"));
    fireEvent.click(screen.getByTestId("turn-changes-restore"));
    expect(onCompareChanges).toHaveBeenNthCalledWith(1, "cp-turn-1");
    expect(onCompareChanges).toHaveBeenNthCalledWith(2, "cp-turn-1");
  });

  it("Pillar E2: usage accumulates cost, limits, routing_role and turn_end routing telemetry cleanly", () => {
    let u = addTurnUsage(emptyUsage(), {
      model: "anthropic:claude-sonnet-4-5",
      input: 1200,
      output: 300,
      cache_read: 500,
      cache_write: 0,
      call_cost_usd: 0.012,
      turn_cost_usd: 0.012,
      session_cost_usd: 0.045,
      cost_known: true,
      turn_cost_limit_usd: 1.5,
      session_cost_limit_usd: 10,
      routing_role: "lead",
    });
    u = addTurnUsage(u, {
      model: "anthropic:claude-haiku-4-5",
      input: 800,
      output: 120,
      cache_read: 0,
      cache_write: 0,
      call_cost_usd: 0.002,
      turn_cost_usd: 0.014,
      session_cost_usd: 0.047,
      cost_known: true,
      routing_role: "worker",
    });
    u = applyTurnRouting(u, {
      lead_calls: 1,
      worker_calls: 2,
      actual_cost_usd: 0.014,
      lead_baseline_cost_usd: 0.036,
      estimated_savings_usd: 0.022,
    });
    u = applySessionLimits(u, { max_cost_usd: 2.0, session_cost_limit_usd: 12.0 });

    expect(u.cost_known).toBe(true);
    expect(u.turn_cost_usd).toBe(0.014);
    expect(u.session_cost_usd).toBe(0.047);
    expect(u.turn_cost_limit_usd).toBe(2.0);
    expect(u.session_cost_limit_usd).toBe(12.0);
    expect(u.routing_role).toBe("worker");
    expect(u.routing?.worker_calls).toBe(2);
    expect(u.routing?.estimated_savings_usd).toBe(0.022);
  });

  it("Pillar E2 & E4: SettingsView mounts DualModelRoutingCard on Models tab and MobilePairingPanel on Channels tab with single h1", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const s = String(url);
        if (s.includes("/v1/settings/routing")) {
          return {
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ ok: true, enabled: false, lead_model: "", worker_model: "" }),
          } as Response;
        }
        if (s.includes("/v1/devices")) {
          return {
            ok: true,
            status: 200,
            text: async () =>
              JSON.stringify({
                ok: true,
                devices: [],
                pending_pairings: [],
                edge: { edge_mode: "sealed", ring: { identity_fingerprint: "ed25519:abc123" } },
                relay: { configured: false, relay_state: "unwired", queued: 0 },
              }),
          } as Response;
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({ ok: true, models: [], providers: [], channels: [] }),
          json: async () => ({ ok: true, models: [], providers: [], channels: [] }),
        } as Response;
      }),
    );

    const { rerender } = render(<SettingsView initialTab="models" />);
    expect(await screen.findByTestId("dual-model-routing-card")).toBeTruthy();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);

    cleanup();
    // Default OSS (developer_only): collapsed disclosure at bottom, pairing panel not mounted until expanded.
    render(<SettingsView initialTab="channels" />);
    const disclosure = screen.getByTestId("companion-edge-dev-disclosure") as HTMLDetailsElement;
    expect(disclosure.open).toBe(false);
    expect(screen.queryByTestId("mobile-pairing-panel")).toBeNull();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);

    cleanup();
    // Ready state: MobilePairingPanel mounts openly on Channels tab with single h1.
    render(
      <SettingsView
        initialTab="channels"
        companionEdge={{
          state: "ready",
          show_sidebar_entry: true,
          show_assistant_phone_tab: true,
          edge_mode: "sealed",
          notice: null,
        }}
      />,
    );
    const panel = await screen.findByTestId("mobile-pairing-panel");
    expect(await screen.findByTestId("desktop-identity-fingerprint")).toBeTruthy();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(panel.querySelector('input[type="text"]')).toBeNull();
    expect(panel.textContent || "").not.toContain("已连接");
    void rerender;
  });

  it("Pillar E3: RightRail review tab mounts TurnChangesPanel while preserving AccessSection", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ ok: true, scope: "last_turn", files: [] }),
        json: async () => ({ ok: true, scope: "last_turn", files: [] }),
      }) as Response),
    );

    render(
      <RightRail
        active
        sessionId="sess-review-1"
        refreshKey={0}
        toolNames={[]}
        running={false}
        kdnaLoad={{ state: "ready", record: null }}
        focusTab={{ tab: "review", key: 1 }}
      />,
    );

    expect(await screen.findByTestId("turn-changes-panel")).toBeTruthy();
    expect(screen.getByTestId("access-section-preserved")).toBeTruthy();
  });

  it("Pillar E4: TasksView mounts MobilePairingPanel alongside phoneDevices and keeps remote-channels", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const s = String(url);
        if (s.includes("/v1/devices")) {
          return {
            ok: true,
            status: 200,
            text: async () =>
              JSON.stringify({
                ok: true,
                devices: [],
                pending_pairings: [],
                edge: { edge_mode: "sealed", ring: { identity_fingerprint: "ed25519:stable-fp" } },
              }),
          } as Response;
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, tasks: [], counts: {}, pending: [], running: [] }),
        } as Response;
      }),
    );

    render(
      <TasksView
        onOpenSession={vi.fn()}
        onOpenChannels={vi.fn()}
        phoneDevices={<div data-testid="phone-connections">PhoneConnections</div>}
        companionEdge={{
          state: "ready",
          show_sidebar_entry: true,
          show_assistant_phone_tab: true,
          edge_mode: "sealed",
          notice: null,
        }}
      />,
    );

    expect(screen.getByTestId("phone-connections")).toBeTruthy();
    expect(screen.getByTestId("remote-channels")).toBeTruthy();
    const pairing = await screen.findByTestId("mobile-pairing-panel");
    expect(await screen.findByTestId("desktop-identity-fingerprint")).toBeTruthy();
    expect(pairing.textContent || "").not.toContain("已连接");
    expect(pairing.querySelector('input[type="text"]')).toBeNull();

    // Default OSS developer_only suppresses phoneDevices / MobilePairingPanel banners in TasksView.
    cleanup();
    render(
      <TasksView
        onOpenSession={vi.fn()}
        onOpenChannels={vi.fn()}
        phoneDevices={<div data-testid="phone-connections">PhoneConnections</div>}
      />,
    );
    expect(screen.getByTestId("remote-channels")).toBeTruthy();
    expect(screen.queryByTestId("phone-connections")).toBeNull();
    expect(screen.queryByTestId("mobile-pairing-panel")).toBeNull();
  });

  it("Pillar E4: TaskDetailView renders workspace_active mode and adopted coordinates cleanly", async () => {
    const adopted = Array.from({ length: 11 }, (_, idx) => ({
      section: "axioms",
      index: idx,
      digest: `sha256:${String(idx).padStart(2, "0")}${"a".repeat(62)}`,
    }));

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          task: {
            task_id: "t-mobile-ws",
            item_id: "task:t-mobile-ws",
            session_id: "__task__t-mobile-ws",
            text: "请用工作区判断检查报告",
            state: "answered",
            source: "mobile",
            source_label: "iPhone",
            device_id: "dev-1",
            device_name: "iPhone",
            created_at: "2026-11-30T10:00:00Z",
            started_at: "",
            finished_at: "",
            result: "已检查完成",
            error: "",
            failure_kind: "",
            attempts: 1,
            handled_by: "",
            handled_at: "",
            answered_by: "",
            answered_via: "",
            session_workspace: "/ws",
            session_agent: "cowork",
            judgment: {
              mode: "workspace_active",
              legacy: false,
              explicit: false,
              selection: null,
              asset: {
                asset_id: "kdna:zh:audit-standards",
                title: "审计专业判断",
                version: "0.6.0",
                state: "active",
                asset_sha256: "b".repeat(64),
              },
              adopted,
              workspace_active: {
                asset_id: "kdna:zh:audit-standards",
                title: "审计专业判断",
                version: "0.6.0",
                digest: "sha256:" + "b".repeat(64),
                adopted,
              },
              read: null,
              hashes: null,
              attempts: [],
            },
          },
        }),
      }) as Response),
    );

    render(<TaskDetailView taskId="t-mobile-ws" onBack={vi.fn()} onOpenBody={vi.fn()} />);

    expect((await screen.findByTestId("task-detail-mode")).textContent).toContain("工作区生效判断");
    expect(screen.getByTestId("task-detail-workspace-active")).toBeTruthy();
    expect(screen.getByTestId("task-detail-asset-title").textContent).toBe("审计专业判断");
    expect(screen.getByTestId("task-detail-asset-version").textContent).toBe("0.6.0");
    expect(screen.getByTestId("task-detail-asset-id").textContent).toBe("kdna:zh:audit-standards");
    expect(screen.getByTestId("task-detail-adopted-list").children).toHaveLength(11);
    expect(screen.queryByTestId("task-detail-body-unavailable")).toBeNull();
  });

  it("Pillar E2: describeCapability preserves all backend detail fields without dropping metadata", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const s = String(url);
        if (s.includes("connector%3Aslack")) {
          return {
            ok: true,
            status: 200,
            text: async () =>
              JSON.stringify({
                ok: true,
                id: "connector:slack",
                kind: "connector",
                title: "Slack",
                summary: "Connect Slack",
                auth: "oauth",
                two_way: true,
                connected: false,
                fields: [{ key: "bot_token", required: true }],
                instructions: ["Step 1", "Step 2"],
                setup_url: "https://api.slack.com/apps",
              }),
          } as Response;
        }
        return {
          ok: true,
          status: 200,
          text: async () =>
            JSON.stringify({
              ok: true,
              id: "kdna_judgment:kdna:zh:audit",
              kind: "kdna_judgment",
              asset_id: "kdna:zh:audit",
              version: "0.6.0",
              sha256: "abc123",
              title: "审计判断",
              summary: "审计口径",
              domain: "audit",
              tags: ["finance", "risk"],
              protected: true,
              locked: true,
              code: "KDNA_PROTECTION_REQUIRES_KEY",
              catalog: [],
              note: "Locked metadata only",
            }),
        } as Response;
      }),
    );

    const conn = await describeCapability("connector:slack");
    expect(conn.ok).toBe(true);
    expect(conn.capability).toMatchObject({
      id: "connector:slack",
      auth: "oauth",
      two_way: true,
      connected: false,
      fields: [{ key: "bot_token", required: true }],
      instructions: ["Step 1", "Step 2"],
      setup_url: "https://api.slack.com/apps",
    });

    const locked = await describeCapability("kdna_judgment:kdna:zh:audit");
    expect(locked.ok).toBe(true);
    expect(locked.capability).toMatchObject({
      asset_id: "kdna:zh:audit",
      version: "0.6.0",
      sha256: "abc123",
      domain: "audit",
      tags: ["finance", "risk"],
      protected: true,
      locked: true,
      note: "Locked metadata only",
      catalog: [],
    });
  });

  it("Pillar E3: RightRail hides TurnChangesPanel on protected assistant/employee/internal sessions", () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);

    const cases = [
      { sessionId: "asst-session-1", protectedSession: true },
      { sessionId: "p0123456789ab#editor#conversation", protectedSession: false },
      { sessionId: "__task__t0123456789ab", protectedSession: false },
    ];

    for (const c of cases) {
      render(
        <RightRail
          active
          sessionId={c.sessionId}
          protectedSession={c.protectedSession}
          refreshKey={0}
          toolNames={[]}
          running={false}
          kdnaLoad={{ state: "ready", record: null }}
          focusTab={{ tab: "review", key: 1 }}
        />,
      );
      expect(screen.queryByTestId("turn-changes-panel")).toBeNull();
      expect(screen.getByTestId("access-section-preserved")).toBeTruthy();
      cleanup();
    }

    const calledChanges = fetchSpy.mock.calls.some(([url]) => String(url).includes("/changes"));
    expect(calledChanges).toBe(false);
  });

  it("Pillar E1: reloaded 0.6 assistant message restores attribution bar and prefills judgment_id on correct", () => {
    const onCorrectJudgment = vi.fn();
    const items = itemsFromMessages([
      { role: "user", content: "按工作区判断审阅" },
      {
        role: "assistant",
        content: "已按 0.6 判断完成。",
        kdna: {
          asset_id: "kdna:zh:review-06",
          title: "0.6 审阅规范",
          version: "0.6.0",
          adopted: [
            { section: "highest_question", index: 1, digest: "1111" },
            { section: "judgments", index: 1, digest: "2222", judgment_id: "j-06-primary" },
          ],
        },
      },
    ]);

    render(
      <Transcript
        items={items}
        onApprove={vi.fn()}
        onCorrectJudgment={onCorrectJudgment}
      />,
    );

    fireEvent.click(screen.getByTestId("completed-turn-process").querySelector("summary")!);
    fireEvent.click(screen.getByTestId("turn-process-sources").querySelector("summary")!);
    expect(screen.getByTestId("turn-attribution-bar").textContent).toContain("0.6 审阅规范");
    fireEvent.click(screen.getByTestId("turn-attribution-correct"));
    expect(onCorrectJudgment).toHaveBeenCalledWith(
      expect.objectContaining({
        kdna: expect.objectContaining({
          asset_id: "kdna:zh:review-06",
          judgment_ids: ["j-06-primary"],
        }),
      }),
    );
  });
});
