import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { FeedbackToJudgmentSheet } from "./FeedbackToJudgmentSheet";
import type { FeedbackProposal } from "../api/kdnaFeedback";

const reviseProposal: FeedbackProposal = {
  proposal_id: "prop-abc123",
  status: "draft_proposal",
  mode: "revise_existing",
  k14_requires_user_confirmation: true,
  persisted_to_kdna: false,
  language: "zh",
  created_at: "2026-11-30T01:00:00Z",
  provenance: {
    task_id: "t000000000001",
    turn_id: "turn-4",
    recorded_at: "2026-11-30T01:00:00Z",
    feedback_text: "不要再先写背景，周报必须先写可核验结果，除非发生未定性故障。",
  },
  target: {
    asset_id: "asset:work:report",
    base_version: "1.0.0",
    target_version: "1.0.1",
    judgment_id: "j:opening",
    asset_title: "周报写作判断",
    protected: false,
  },
  before: {
    title: "周报写作判断",
    question: "周报开头先写什么？",
    judgment: "总是先写背景再写结论。",
    conditions: "常规项目周报",
    why: "方便新人了解背景",
    form: "rule",
    answer_kind: "guidance",
    version: "1.0.0",
  },
  draft: {
    title: "周报写作判断",
    summary: "周报写作判断",
    version: "1.0.1",
    judgment_id: "j:opening",
    question: "周报开头先写什么？",
    judgment: "不要再先写背景，周报必须先写可核验结果，除非发生未定性故障。",
    why: "管理层先看结论",
    conditions: "常规项目周报",
    form: "rule",
    answer_kind: "guidance",
    exception_hint: "除非发生未定性故障",
  },
  diff: [
    {
      field: "judgment",
      label: "判断结论",
      before: "总是先写背景再写结论。",
      after: "不要再先写背景，周报必须先写可核验结果，除非发生未定性故障。",
      changed: true,
    },
    {
      field: "version",
      label: "版本号",
      before: "1.0.0",
      after: "1.0.1",
      changed: true,
    },
  ],
  conflicts: [
    {
      kind: "potential_conflict",
      severity: "warning",
      message: "该反馈可能与原版本判断方向冲突或构成改写，请核对旧版与新版差异后再确认。",
    },
    {
      kind: "exception_detected",
      severity: "info",
      message: "检测到例外/限定条件线索（「除非发生未定性故障」）。",
    },
  ],
};

beforeEach(async () => {
  await initI18n().changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("FeedbackToJudgmentSheet", () => {
  it("loads draft proposal without writing to .kdna until user clicks confirm (K14)", async () => {
    const calls: { url: string; method: string; body?: Record<string, unknown> }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        calls.push({ url: String(input), method: init?.method || "GET", body });
        if (String(input).endsWith("/v1/kdna/feedback/propose")) {
          return { ok: true, json: async () => ({ ok: true, proposal: reviseProposal }) };
        }
        if (String(input).endsWith("/confirm")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              status: "confirmed",
              proposal_id: reviseProposal.proposal_id,
              mode: "revise_existing",
              asset_id: "asset:work:report",
              base_version: "1.0.0",
              version: "1.0.1",
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    const onConfirmed = vi.fn();
    const onClose = vi.fn();

    render(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={reviseProposal.provenance.feedback_text}
        assetId="asset:work:report"
        assetVersion="1.0.0"
        judgmentId="j:opening"
        onClose={onClose}
        onConfirmed={onConfirmed}
      />,
    );

    expect((await screen.findByTestId("kdna-feedback-mode")).textContent).toContain("1.0.0 → 1.0.1");
    expect(screen.getByTestId("kdna-feedback-k14-notice").textContent).toContain("仅在你点击下方确认按钮后");
    expect(screen.getByTestId("kdna-feedback-provenance").textContent).toContain("t000000000001");
    expect(screen.getByTestId("kdna-feedback-provenance").textContent).toContain("turn-4");
    expect(screen.getByTestId("kdna-feedback-alerts").textContent).toContain("方向冲突");
    expect(screen.getByTestId("kdna-feedback-alerts").textContent).toContain("除非发生未定性故障");

    const diff = within(screen.getByTestId("kdna-feedback-diff"));
    expect(diff.getByText("总是先写背景再写结论。")).toBeTruthy();
    expect(diff.getByText("1.0.1")).toBeTruthy();

    // Before clicking confirm, ONLY propose was called — never confirm!
    expect(calls.map((c) => c.url)).toEqual([expect.stringContaining("/v1/kdna/feedback/propose")]);
    expect(onConfirmed).not.toHaveBeenCalled();

    // User edits the judgment text and adds a note, then clicks explicit confirm
    fireEvent.change(screen.getByTestId("kdna-feedback-judgment-input"), {
      target: { value: "周报首段必须先写可核验结论，未定性故障除外。" },
    });
    fireEvent.change(screen.getByTestId("kdna-feedback-note-input"), {
      target: { value: "来自周报复盘" },
    });
    fireEvent.click(screen.getByTestId("kdna-feedback-confirm"));

    expect((await screen.findByTestId("kdna-feedback-confirmed")).textContent).toContain("1.0.1");
    expect(screen.getByTestId("kdna-feedback-confirmed").textContent).toContain("1.0.0");
    expect(onConfirmed).toHaveBeenCalledWith(expect.objectContaining({ ok: true, version: "1.0.1" }));

    const confirmCall = calls.find((c) => c.url.endsWith("/confirm"));
    expect(confirmCall?.body).toMatchObject({
      confirmed_by_user: true,
      note: "来自周报复盘",
      edited_fields: {
        judgment: "周报首段必须先写可核验结论，未定性故障除外。",
        version: "1.0.1",
      },
    });
  });

  it("closes cleanly on cancel or discard without writing any KDNA version", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => ({ ok: true, json: async () => ({ ok: true }) }));
    vi.stubGlobal("fetch", fetchMock);
    const onClose = vi.fn();

    render(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={reviseProposal.provenance.feedback_text}
        initialProposal={reviseProposal}
        onClose={onClose}
      />,
    );

    fireEvent.click(screen.getByTestId("kdna-feedback-discard"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining(`/v1/kdna/feedback/proposals/${reviseProposal.proposal_id}/discard`),
      expect.objectContaining({ method: "POST" }),
    );
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/confirm"))).toBe(false);
  });

  it("keeps edits intact when validation fails or backend refuses confirmation", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        json: async () => ({ ok: false, code: "KDNA_REVISION_VERSION_NOT_NEW", error: "版本必须递增" }),
      })),
    );

    render(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={reviseProposal.provenance.feedback_text}
        initialProposal={reviseProposal}
        onClose={() => {}}
      />,
    );

    fireEvent.change(screen.getByTestId("kdna-feedback-judgment-input"), { target: { value: "" } });
    fireEvent.click(screen.getByTestId("kdna-feedback-confirm"));
    expect((await screen.findByTestId("kdna-feedback-error")).textContent).toContain("不能为空");

    fireEvent.change(screen.getByTestId("kdna-feedback-judgment-input"), { target: { value: "保留用户的编辑内容" } });
    fireEvent.click(screen.getByTestId("kdna-feedback-confirm"));
    expect((await screen.findByTestId("kdna-feedback-error")).textContent).toContain("版本必须递增");
    expect((screen.getByTestId("kdna-feedback-judgment-input") as HTMLTextAreaElement).value).toBe("保留用户的编辑内容");
  });

  it("includes composite in answer_kind options and preserves extended non-core kinds without overwriting (P2-5)", () => {
    const compositeProposal: FeedbackProposal = {
      ...reviseProposal,
      draft: {
        ...reviseProposal.draft,
        answer_kind: "composite",
      },
    };
    const { rerender } = render(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={compositeProposal.provenance.feedback_text}
        initialProposal={compositeProposal}
        onClose={() => {}}
      />,
    );
    const select = screen.getByTestId("kdna-feedback-kind-select") as HTMLSelectElement;
    expect(select.value).toBe("composite");
    expect(Array.from(select.options).map((o) => o.value)).toContain("composite");

    const extendedProposal: FeedbackProposal = {
      ...reviseProposal,
      proposal_id: "prop-extended-priority",
      draft: {
        ...reviseProposal.draft,
        answer_kind: "priority",
      },
    };
    rerender(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={extendedProposal.provenance.feedback_text}
        initialProposal={extendedProposal}
        onClose={() => {}}
      />,
    );
    const extendedSelect = screen.getByTestId("kdna-feedback-kind-select") as HTMLSelectElement;
    expect(extendedSelect.value).toBe("priority");
    expect(Array.from(extendedSelect.options).map((o) => o.value)).toContain("priority");
  });

  it("localizes all 17 CORE_ANSWER_KIND_OPTIONS cleanly in Chinese and English with zero raw schema tokens in Chinese UI", async () => {
    const { rerender } = render(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={reviseProposal.provenance.feedback_text}
        initialProposal={reviseProposal}
        onClose={() => {}}
      />,
    );

    const zhSelect = screen.getByTestId("kdna-feedback-kind-select") as HTMLSelectElement;
    expect(zhSelect.options.length).toBe(17);
    for (const option of Array.from(zhSelect.options)) {
      // Every option value stays canonical English schema token, while visible label is Chinese
      expect(/^[a-z]+$/.test(option.value)).toBe(true);
      expect(/[\u4e00-\u9fff]/.test(option.textContent || "")).toBe(true);
      expect(option.textContent).not.toBe(option.value);
    }

    await initI18n().changeLanguage("en");
    rerender(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={reviseProposal.provenance.feedback_text}
        initialProposal={reviseProposal}
        onClose={() => {}}
      />,
    );
    const enSelect = screen.getByTestId("kdna-feedback-kind-select") as HTMLSelectElement;
    expect(enSelect.options[0].textContent).toBe("Guidance");
    expect(Array.from(enSelect.options).find((o) => o.value === "applicability")?.textContent).toBe(
      "Applicability",
    );
  });

  it("provides 3-way feedback triage clarity and 1-click Continue in Creation Studio handoff", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => ({ ok: true, json: async () => ({ ok: true }) }));
    vi.stubGlobal("fetch", fetchMock);
    const onClose = vi.fn();
    const onOpenInStudio = vi.fn();

    render(
      <FeedbackToJudgmentSheet
        open
        taskId="t000000000001"
        turnId="turn-4"
        feedbackText={reviseProposal.provenance.feedback_text}
        initialProposal={reviseProposal}
        onClose={onClose}
        onOpenInStudio={onOpenInStudio}
      />,
    );

    // 3-way triage options exist
    expect(screen.getByTestId("kdna-feedback-triage-once")).toBeTruthy();
    expect(screen.getByTestId("kdna-feedback-triage-exception")).toBeTruthy();
    expect(screen.getByTestId("kdna-feedback-triage-lasting")).toBeTruthy();

    // Switch to once_only — hides KDNA save form
    fireEvent.click(screen.getByTestId("kdna-feedback-triage-once"));
    expect(screen.getByTestId("kdna-feedback-once-panel")).toBeTruthy();
    expect(screen.queryByTestId("kdna-feedback-confirm")).toBeNull();

    // Switch to one_time_exception
    fireEvent.click(screen.getByTestId("kdna-feedback-triage-exception"));
    expect(screen.getByTestId("kdna-feedback-exception-panel")).toBeTruthy();

    // Switch back to lasting_judgment and trigger 1-click Creation Studio handoff
    fireEvent.click(screen.getByTestId("kdna-feedback-triage-lasting"));
    fireEvent.click(screen.getByTestId("kdna-feedback-open-studio"));
    expect(onOpenInStudio).toHaveBeenCalledWith(
      expect.objectContaining({
        startingPath: "revise_or_derive",
        sourceAssetId: "asset:work:report",
        sourceAssetVersion: "1.0.0",
        revisionMode: "revise",
      }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/confirm"))).toBe(false);
  });
});
