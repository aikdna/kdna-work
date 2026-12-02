import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import {
  acceptConsolidationProposal,
  type MemoryConsolidationProposal,
} from "../api/memoryConsolidation";
import { MemoryConsolidationCard, type MemoryConsolidationApi } from "./MemoryConsolidationCard";

initI18n();

const FORBIDDEN_JARGON = [
  "kdna:me:preferences",
  "bounded_memory",
  "user_profile.md",
  "agent_notes.md",
  "tripwire",
  "axiom",
];

function makeProposals(): MemoryConsolidationProposal[] {
  return [
    {
      proposal_id: "p-habit",
      kind: "new_habit",
      status: "pending",
      statement: "总结周报时先列 3 条关键风险，再写常规进展",
      source_excerpt: "以后周报都先把风险放最前面",
      target: "personal_asset",
    },
    {
      proposal_id: "p-conflict",
      kind: "conflict",
      status: "pending",
      statement: "给团队写同步消息保持口语简短，不超过 5 行",
      existing_statement: "所有对外和对内消息都采用正式书面长文格式",
      not_when_candidates: ["对外给投资人或法务发函时除外"],
      target: "personal_asset",
    },
    {
      proposal_id: "p-dedup",
      kind: "dedup_merge",
      status: "pending",
      statement: "代码评审优先指出安全隐患与边界条件",
      duplicate_statements: ["评审代码先看安全问题", "CR 重点查边界条件"],
      target: "agent_notes",
    },
    {
      proposal_id: "p-exc",
      kind: "exception_candidate",
      status: "pending",
      statement: "回复默认使用简体中文",
      existing_statement: "回复一律使用简体中文",
      not_when_candidates: ["用户明确要求英文邮件草稿时"],
      target: "user_profile",
    },
  ];
}

function makeMockApi(
  proposals: MemoryConsolidationProposal[] = makeProposals(),
  overrides: Partial<MemoryConsolidationApi> = {},
): MemoryConsolidationApi {
  return {
    listProposals: vi.fn(async () => ({ ok: true, proposals })),
    acceptProposal: vi.fn(async (proposalId) => ({
      ok: true,
      proposal_id: proposalId,
      status: "accepted",
      version: "0.1.3",
    })),
    dismissProposal: vi.fn(async (proposalId) => ({
      ok: true,
      proposal_id: proposalId,
      status: "dismissed",
    })),
    ...overrides,
  };
}

describe("MemoryConsolidationCard", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
  });

  it("renders null with zero placeholder when there are no pending proposals", async () => {
    const api = makeMockApi([]);
    const { container } = render(<MemoryConsolidationCard api={api} />);
    await waitFor(() => expect(api.listProposals).toHaveBeenCalledTimes(1));
    expect(container.firstChild).toBeNull();
    expect(screen.queryByTestId("memory-consolidation-card")).toBeNull();
  });

  it("renders all 4 proposal kinds cleanly with conflict comparison and zero forbidden jargon", async () => {
    const api = makeMockApi();
    const { container } = render(<MemoryConsolidationCard api={api} />);

    await screen.findByTestId("memory-consolidation-card");
    expect(screen.getByText("新习惯")).toBeTruthy();
    expect(screen.getByText("偏好冲突")).toBeTruthy();
    expect(screen.getByText("重复合并")).toBeTruthy();
    expect(screen.getByText("例外补充")).toBeTruthy();
    expect(screen.getByTestId("consolidation-compare-p-conflict")).toBeTruthy();
    expect(screen.getByText("所有对外和对内消息都采用正式书面长文格式")).toBeTruthy();

    // Never uses <h1> inside Settings/Memory sections
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();

    // Strict FORBIDDEN_JARGON check
    const rendered = (container.textContent || "").toLowerCase();
    for (const term of FORBIDDEN_JARGON) {
      expect(rendered).not.toContain(term.toLowerCase());
    }
  });

  it("sends confirmed_by_user: true and optional exception condition on accept, and removes card", async () => {
    const api = makeMockApi([makeProposals()[1]]);
    const onAccepted = vi.fn();
    const onProposalsChange = vi.fn();

    const { container } = render(
      <MemoryConsolidationCard
        api={api}
        onAccepted={onAccepted}
        onProposalsChange={onProposalsChange}
      />,
    );

    const input = (await screen.findByTestId(
      "consolidation-exception-p-conflict",
    )) as HTMLInputElement;
    expect(input.value).toBe("对外给投资人或法务发函时除外");

    fireEvent.change(input, { target: { value: "正式合同评审除外" } });
    fireEvent.click(screen.getByTestId("consolidation-accept-p-conflict"));

    await waitFor(() => expect(api.acceptProposal).toHaveBeenCalledTimes(1));
    expect(api.acceptProposal).toHaveBeenCalledWith("p-conflict", {
      confirmed_by_user: true,
      statement: "给团队写同步消息保持口语简短，不超过 5 行",
      not_when: "正式合同评审除外",
      target: "personal_asset",
    });
    expect(onAccepted).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(container.firstChild).toBeNull());
  });

  it("dismisses a proposal and hides the card once all proposals are handled", async () => {
    const api = makeMockApi([makeProposals()[0]]);
    const onDismissed = vi.fn();

    const { container } = render(
      <MemoryConsolidationCard api={api} onDismissed={onDismissed} />,
    );

    await screen.findByTestId("consolidation-dismiss-p-habit");
    fireEvent.click(screen.getByTestId("consolidation-dismiss-p-habit"));

    await waitFor(() => expect(api.dismissProposal).toHaveBeenCalledWith("p-habit"));
    expect(onDismissed).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(container.firstChild).toBeNull());
  });

  it("surfaces honest jargon-free error when bounded memory returns memory_full or uppercase MEMORY_FULL", async () => {
    for (const code of ["memory_full", "MEMORY_FULL"]) {
      const api = makeMockApi([makeProposals()[2]], {
        acceptProposal: vi.fn(async () => ({
          ok: false,
          code,
          error: "bounded_memory full",
        })),
      });

      const { container } = render(<MemoryConsolidationCard api={api} />);
      await screen.findByTestId("consolidation-accept-p-dedup");
      fireEvent.click(screen.getByTestId("consolidation-accept-p-dedup"));

      const alert = await screen.findByTestId("consolidation-error-p-dedup");
      expect(alert.textContent).toContain("已满");
      expect(alert.textContent).not.toContain("MEMORY_FULL");
      expect(alert.textContent).not.toContain("memory_full");
      const rendered = (container.textContent || "").toLowerCase();
      for (const term of FORBIDDEN_JARGON) {
        expect(rendered).not.toContain(term.toLowerCase());
      }
      cleanup();
    }
  });

  it("never exposes raw backend English machine error codes on accept or dismiss failure", async () => {
    const api = makeMockApi([makeProposals()[0]], {
      acceptProposal: vi.fn(async () => ({
        ok: false,
        code: "BOUNDED_MEMORY_WRITE_FAILED",
        error: "bounded_memory write failed: EACCES user_profile.md",
      })),
      dismissProposal: vi.fn(async () => ({
        ok: false,
        code: "PROPOSAL_ALREADY_ACCEPTED",
        error: "proposal already finalized in backend",
      })),
    });

    const { container } = render(<MemoryConsolidationCard api={api} />);
    await screen.findByTestId("consolidation-accept-p-habit");

    fireEvent.click(screen.getByTestId("consolidation-accept-p-habit"));
    const acceptErr = await screen.findByTestId("consolidation-error-p-habit");
    expect(acceptErr.textContent).toContain("保存失败");
    expect(acceptErr.textContent).not.toContain("BOUNDED_MEMORY_WRITE_FAILED");
    expect(acceptErr.textContent).not.toContain("EACCES");

    fireEvent.click(screen.getByTestId("consolidation-dismiss-p-habit"));
    const dismissErr = await screen.findByTestId("consolidation-error-p-habit");
    expect(dismissErr.textContent).toContain("已被处理");
    expect(dismissErr.textContent).not.toContain("PROPOSAL_ALREADY_ACCEPTED");
    expect(dismissErr.textContent).not.toContain("finalized");

    const rendered = (container.textContent || "").toLowerCase();
    for (const term of FORBIDDEN_JARGON) {
      expect(rendered).not.toContain(term.toLowerCase());
    }
  });

  it("explicitly sends not_when: [] when user clears pre-populated exception candidates", async () => {
    const api = makeMockApi([makeProposals()[1]]);
    render(<MemoryConsolidationCard api={api} />);

    const input = (await screen.findByTestId(
      "consolidation-exception-p-conflict",
    )) as HTMLInputElement;
    expect(input.value).toBe("对外给投资人或法务发函时除外");

    fireEvent.change(input, { target: { value: "   " } });
    fireEvent.click(screen.getByTestId("consolidation-accept-p-conflict"));

    await waitFor(() => expect(api.acceptProposal).toHaveBeenCalledTimes(1));
    expect(api.acceptProposal).toHaveBeenCalledWith("p-conflict", {
      confirmed_by_user: true,
      statement: "给团队写同步消息保持口语简短，不超过 5 行",
      not_when: [],
      target: "personal_asset",
    });
  });

  it("acceptConsolidationProposal preserves explicit empty not_when: [] in JSON body", async () => {
    const fetchSpy = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        ({
          ok: true,
          status: 200,
          text: async () =>
            JSON.stringify({ ok: true, proposal_id: "p-clear", status: "accepted" }),
        }) as Response,
    );
    vi.stubGlobal("fetch", fetchSpy);
    try {
      await acceptConsolidationProposal("p-clear", {
        confirmed_by_user: true,
        statement: "保持简洁",
        not_when: [],
      });
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      const init = fetchSpy.mock.calls[0]?.[1];
      const body = JSON.parse(String(init?.body ?? "{}"));
      expect(body).toHaveProperty("not_when");
      expect(body.not_when).toEqual([]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("preserves all multi-item not_when_candidates on direct accept without dropping 2..N", async () => {
    const multiProposal: MemoryConsolidationProposal = {
      proposal_id: "p-multi",
      kind: "exception_candidate",
      status: "pending",
      statement: "同步消息默认使用口语化要点列出",
      existing_statement: "同步消息一律使用要点",
      not_when_candidates: [
        "对外给投资人发函时",
        "法务合规审查时",
        "紧急故障通告时",
      ],
      target: "personal_asset",
    };

    // Case 1: loaded via listProposals / syncPending
    const api = makeMockApi([multiProposal]);
    render(<MemoryConsolidationCard api={api} />);

    const input = (await screen.findByTestId(
      "consolidation-exception-p-multi",
    )) as HTMLInputElement;
    expect(input.value).toBe("对外给投资人发函时；法务合规审查时；紧急故障通告时");

    fireEvent.click(screen.getByTestId("consolidation-accept-p-multi"));
    await waitFor(() => expect(api.acceptProposal).toHaveBeenCalledTimes(1));
    expect(api.acceptProposal).toHaveBeenCalledWith("p-multi", {
      confirmed_by_user: true,
      statement: "同步消息默认使用口语化要点列出",
      not_when: ["对外给投资人发函时", "法务合规审查时", "紧急故障通告时"],
      target: "personal_asset",
    });

    cleanup();

    // Case 2: initialized directly via initialProposals prop
    const apiInit = makeMockApi([multiProposal]);
    render(<MemoryConsolidationCard api={apiInit} initialProposals={[multiProposal]} />);
    const initInput = screen.getByTestId(
      "consolidation-exception-p-multi",
    ) as HTMLInputElement;
    expect(initInput.value).toBe("对外给投资人发函时；法务合规审查时；紧急故障通告时");
  });

  it("toggles and appends candidate chips without overwriting other exception entries", async () => {
    const multiProposal: MemoryConsolidationProposal = {
      proposal_id: "p-chips",
      kind: "exception_candidate",
      status: "pending",
      statement: "总结优先给结论",
      not_when_candidates: [
        "对外给投资人发函时",
        "法务合规审查时",
        "紧急故障通告时",
      ],
      target: "personal_asset",
    };
    const api = makeMockApi([multiProposal]);
    render(<MemoryConsolidationCard api={api} />);

    const input = (await screen.findByTestId(
      "consolidation-exception-p-chips",
    )) as HTMLInputElement;
    expect(input.value).toBe("对外给投资人发函时；法务合规审查时；紧急故障通告时");

    // Clicking an already-included chip removes only that item, keeping the other two intact
    fireEvent.click(screen.getByRole("button", { name: "法务合规审查时" }));
    expect(input.value).toBe("对外给投资人发函时；紧急故障通告时");

    // Clicking it again appends it back without overwriting existing items
    fireEvent.click(screen.getByRole("button", { name: "法务合规审查时" }));
    expect(input.value).toBe("对外给投资人发函时；紧急故障通告时；法务合规审查时");

    // Clicking chips after entering custom text appends with "；" and deduplicates
    fireEvent.change(input, { target: { value: "季度财报定稿时" } });
    fireEvent.click(screen.getByRole("button", { name: "对外给投资人发函时" }));
    expect(input.value).toBe("季度财报定稿时；对外给投资人发函时");
    fireEvent.click(screen.getByRole("button", { name: "紧急故障通告时" }));
    expect(input.value).toBe("季度财报定稿时；对外给投资人发函时；紧急故障通告时");

    fireEvent.click(screen.getByTestId("consolidation-accept-p-chips"));
    await waitFor(() => expect(api.acceptProposal).toHaveBeenCalledTimes(1));
    expect(api.acceptProposal).toHaveBeenCalledWith("p-chips", {
      confirmed_by_user: true,
      statement: "总结优先给结论",
      not_when: ["季度财报定稿时", "对外给投资人发函时", "紧急故障通告时"],
      target: "personal_asset",
    });
  });
});
