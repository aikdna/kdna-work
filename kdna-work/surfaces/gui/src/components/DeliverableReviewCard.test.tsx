import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { DeliverableReviewCard } from "./DeliverableReviewCard";
import { TextDiffView } from "./TextDiffView";
import type {
  DeliverableDecisionResult,
  DeliverableDiff,
  DeliverableRevision,
  DeliverableStack,
} from "../api/projectDeliverables";

initI18n();
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SHA_1 = "1".repeat(64);
const SHA_2 = "2".repeat(64);

function sampleDiff(): DeliverableDiff {
  return {
    available: true,
    reason: "",
    from_revision_id: "a-draft-1",
    to_revision_id: "a-draft-2",
    from_draft_number: 1,
    to_draft_number: 2,
    from_label_zh: "第 1 稿",
    to_label_zh: "第 2 稿",
    from_label_en: "Draft 1",
    to_label_en: "Draft 2",
    from_sha256: SHA_1,
    to_sha256: SHA_2,
    added_lines: 2,
    removed_lines: 2,
    unchanged_lines: 3,
    unified_diff:
      "--- 第 1 稿\n+++ 第 2 稿\n@@ -1,5 +1,5 @@\n # 社区读书会活动通知\n-时间：本周六 14:00 - 16:00\n-地点：社区图书馆二层阅览室\n+时间：本周日 15:00 - 17:00\n+地点：社区图书馆二层阅览室（含腾讯会议线上入口）\n 主题：《极简沟通》\n 报名：周四前接龙",
    hunks: [
      {
        header: "@@ -1,5 +1,5 @@",
        old_start: 1,
        old_count: 5,
        new_start: 1,
        new_count: 5,
        lines: [
          { kind: "context", old_line: 1, new_line: 1, text: "# 社区读书会活动通知" },
          { kind: "remove", old_line: 2, new_line: null, text: "时间：本周六 14:00 - 16:00" },
          { kind: "remove", old_line: 3, new_line: null, text: "地点：社区图书馆二层阅览室" },
          { kind: "add", old_line: null, new_line: 2, text: "时间：本周日 15:00 - 17:00" },
          { kind: "add", old_line: null, new_line: 3, text: "地点：社区图书馆二层阅览室（含腾讯会议线上入口）" },
          { kind: "context", old_line: 4, new_line: 4, text: "主题：《极简沟通》" },
          { kind: "context", old_line: 5, new_line: 5, text: "报名：周四前接龙" },
        ],
      },
    ],
    summary_zh: "较第 1 稿新增 2 行、删除 2 行",
    summary_en: "+2 / -2 lines vs Draft 1",
  };
}

function sampleStack(): DeliverableStack {
  const rev1: DeliverableRevision = {
    deliverable_id: "d-reading-club-01",
    revision_id: "a-draft-1",
    artifact_id: "a-draft-1",
    attempt_id: "p1#j-writer#t1#attempt1",
    attempt: "p1#j-writer#t1#attempt1",
    attempt_number: 1,
    task_id: "t1",
    task_title: "撰写读书会通知初稿",
    draft_number: 1,
    draft_label_zh: "第 1 稿",
    draft_label_en: "Draft 1",
    revision_number: 0,
    name: "读书会通知.md",
    path: "读书会通知.md",
    sha256: SHA_1,
    artifact_sha256: SHA_1,
    report_sha256: "a".repeat(64),
    review_token: "b".repeat(64),
    author_id: "j-writer",
    author_name: "李岚",
    delivered_at: 1795920000,
    owner_delivery_status: "superseded",
    review: {
      status: "assessment_recorded",
      evidence_linked: true,
      reviewer_name: "陈实",
      reviewer_session: "p1#j-reviewer#t-rev1#check1",
      review_task_id: "t-rev1",
      verdict: "assessment_recorded",
      link_reason: null,
      link_reason_text: "",
      verified_check_count: 3,
      total_check_count: 3,
      checks: [],
      findings: [],
      evidence_catalog: [
        {
          short_id: "E1",
          raw_call_id: "call_01_r1_read",
          tool_name: "read_file",
          kind: "source_read",
          target_path: "读书会通知.md",
          sha256: SHA_1,
          bytes: 120,
          summary_zh: "读取交付稿「读书会通知.md」",
          summary_en: "Read draft source '读书会通知.md'",
        },
      ],
    },
    diff_from_previous: null,
    is_latest_active: false,
    stack_role: "superseded",
    collapsed_by_default: true,
    decision: null,
    allowed_actions: ["rollback"],
  };

  const rev2: DeliverableRevision = {
    deliverable_id: "d-reading-club-01",
    revision_id: "a-draft-2",
    artifact_id: "a-draft-2",
    attempt_id: "p1#j-writer#t2#attempt2",
    attempt: "p1#j-writer#t2#attempt2",
    attempt_number: 1,
    task_id: "t2",
    task_title: "周六改周日修订稿",
    draft_number: 2,
    draft_label_zh: "第 2 稿",
    draft_label_en: "Draft 2",
    revision_number: 1,
    name: "读书会通知.md",
    path: "读书会通知.md",
    sha256: SHA_2,
    artifact_sha256: SHA_2,
    report_sha256: "c".repeat(64),
    review_token: "d".repeat(64),
    author_id: "j-writer",
    author_name: "李岚",
    delivered_at: 1795923600,
    owner_delivery_status: "pending",
    review: {
      status: "assessment_recorded",
      evidence_linked: true,
      reviewer_name: "陈实",
      reviewer_session: "p1#j-reviewer#t-rev2#check2",
      review_task_id: "t-rev2",
      verdict: "assessment_recorded",
      link_reason: null,
      link_reason_text: "",
      verified_check_count: 6,
      total_check_count: 6,
      checks: [],
      findings: [],
      evidence_catalog: [
        {
          short_id: "E1",
          raw_call_id: "call_01_r2_read_draft",
          tool_name: "read_file",
          kind: "source_read",
          target_path: "读书会通知.md",
          sha256: SHA_2,
          bytes: 168,
          summary_zh: "读取交付稿「读书会通知.md」",
          summary_en: "Read draft source '读书会通知.md'",
        },
        {
          short_id: "E2",
          raw_call_id: "call_02_r2_run_check",
          tool_name: "run_shell",
          kind: "command",
          target_path: "python3 check_notice.py",
          sha256: "e".repeat(64),
          bytes: 0,
          summary_zh: "执行核验命令：python3 check_notice.py",
          summary_en: "Ran verification command: python3 check_notice.py",
        },
      ],
    },
    diff_from_previous: sampleDiff(),
    is_latest_active: true,
    stack_role: "latest_active",
    collapsed_by_default: false,
    decision: null,
    allowed_actions: ["accept", "return"],
  };

  return {
    deliverable_id: "d-reading-club-01",
    project_id: "p123456abcdef",
    name: "读书会通知.md",
    path: "读书会通知.md",
    revision_count: 2,
    superseded_count: 1,
    stack_status: "pending",
    needs_owner_decision: true,
    active_revision_id: rev2.revision_id,
    active_attempt_id: rev2.attempt_id,
    active_sha256: rev2.sha256,
    active_draft_number: 2,
    latest_revision_id: rev2.revision_id,
    latest_draft_number: 2,
    active_revision: rev2,
    revisions: [rev1, rev2],
    superseded_revisions: [rev1],
    latest_decision: null,
    decision_history: [],
  };
}

describe("TextDiffView", () => {
  it("renders added/removed lines and collapses long unchanged context runs", () => {
    const longDiff: DeliverableDiff = {
      ...sampleDiff(),
      hunks: [
        {
          header: "@@ -1,9 +1,9 @@",
          old_start: 1,
          old_count: 9,
          new_start: 1,
          new_count: 9,
          lines: [
            { kind: "context", old_line: 1, new_line: 1, text: "行 1" },
            { kind: "context", old_line: 2, new_line: 2, text: "未变行 A" },
            { kind: "context", old_line: 3, new_line: 3, text: "未变行 B" },
            { kind: "context", old_line: 4, new_line: 4, text: "未变行 C" },
            { kind: "context", old_line: 5, new_line: 5, text: "未变行 D" },
            { kind: "context", old_line: 6, new_line: 6, text: "行 6" },
            { kind: "remove", old_line: 7, new_line: null, text: "时间：本周六 14:00" },
            { kind: "add", old_line: null, new_line: 7, text: "时间：本周日 15:00" },
          ],
        },
      ],
    };
    render(<TextDiffView diff={longDiff} collapseContextOver={4} />);
    expect(screen.getByText("第 1 稿 → 第 2 稿")).toBeTruthy();
    expect(screen.getByText("时间：本周六 14:00")).toBeTruthy();
    expect(screen.getByText("时间：本周日 15:00")).toBeTruthy();
    // Middle 4 unchanged lines are folded by default
    expect(screen.queryByText("未变行 B")).toBeNull();
    fireEvent.click(screen.getByTestId("diff-expand-fold-0-0"));
    expect(screen.getByText("未变行 B")).toBeTruthy();
  });
});

describe("DeliverableReviewCard", () => {
  it("shows latest active draft, collapsed superseded history, clickable E1/E2 evidence chips, and inline diff", () => {
    const stack = sampleStack();
    render(<DeliverableReviewCard projectId="p123456abcdef" stack={stack} />);

    // Latest draft and real 6/6 verified badge are prominently visible
    expect(screen.getByTestId("drc-draft-pill").textContent).toContain("第 2 稿 · 最新");
    expect(screen.getByTestId("drc-review-badge").textContent).toContain("已核验（6/6 项证据已对应）");

    // Superseded draft 1 is collapsed by default (zero noise in initial view)
    expect(screen.queryByTestId("drc-history-list")).toBeNull();
    expect(screen.getByTestId("drc-toggle-history").textContent).toContain("已折叠 1 稿");

    // Clicking E1 chip reveals host SHA-256 and tool provenance
    fireEvent.click(screen.getByTestId("evidence-chip-E1"));
    const inspector = screen.getByTestId("drc-evidence-inspector");
    expect(within(inspector).getByTestId("drc-chip-sha256").textContent).toBe(SHA_2);
    expect(inspector.textContent).toContain("read_file");
    expect(inspector.textContent).toContain("call_01_r2_read_draft");

    // Clicking diff toggle renders unified line diff against Draft 1
    fireEvent.click(screen.getByTestId("drc-toggle-diff"));
    const diffView = screen.getByTestId("text-diff-view");
    expect(diffView.textContent).toContain("时间：本周六 14:00 - 16:00");
    expect(diffView.textContent).toContain("时间：本周日 15:00 - 17:00");

    // Expanding historical drafts shows Draft 1 with rollback option
    fireEvent.click(screen.getByTestId("drc-toggle-history"));
    expect(screen.getByTestId("drc-history-item-a-draft-1").textContent).toContain("第 1 稿");
  });

  it("submits strictly version-bound finalize and rollback decisions with exact revision_id, attempt_id, and sha256", async () => {
    const stack = sampleStack();
    const submitDecision = vi.fn().mockImplementation(
      async (deliverableId, payload): Promise<DeliverableDecisionResult> => ({
        idempotent: false,
        decision: {
          id: "m-dec-1",
          at: 1795925000,
          source: "deliverable_decision",
          deliverable_id: deliverableId,
          action: payload.action,
          revision_id: payload.revision_id,
          attempt_id: payload.attempt_id,
          sha256: payload.sha256,
          task_id: payload.revision_id === "a-draft-1" ? "t1" : "t2",
          draft_number: payload.revision_id === "a-draft-1" ? 1 : 2,
          draft_label_zh: payload.revision_id === "a-draft-1" ? "第 1 稿" : "第 2 稿",
          draft_label_en: payload.revision_id === "a-draft-1" ? "Draft 1" : "Draft 2",
          feedback: payload.feedback || "",
          from_revision_id: payload.action === "rollback" ? "a-draft-2" : "",
          from_sha256: payload.action === "rollback" ? SHA_2 : "",
          decided_by: "user",
        },
        stack: {
          ...stack,
          stack_status: payload.action === "accept" ? "accepted" : "rolled_back",
          active_revision_id: payload.revision_id,
          active_sha256: payload.sha256,
        },
      }),
    );
    const onRecorded = vi.fn();

    render(
      <DeliverableReviewCard
        projectId="p123456abcdef"
        stack={stack}
        onSubmitDecision={submitDecision}
        onDecisionRecorded={onRecorded}
      />,
    );

    // 1. Finalize Draft 2 -> binds strictly to a-draft-2 + SHA_2
    fireEvent.click(screen.getByTestId("drc-action-accept"));
    expect(screen.getByTestId("drc-confirm-panel").textContent).toContain("第 2 稿");
    fireEvent.click(screen.getByTestId("drc-confirm-submit"));
    await waitFor(() => expect(submitDecision).toHaveBeenCalledTimes(1));
    expect(submitDecision).toHaveBeenLastCalledWith("d-reading-club-01", {
      action: "accept",
      revision_id: "a-draft-2",
      attempt_id: "p1#j-writer#t2#attempt2",
      sha256: SHA_2,
      feedback: "",
    });
    expect(onRecorded).toHaveBeenCalledTimes(1);

    // 2. Rollback to previous draft (Draft 1) -> binds strictly to a-draft-1 + SHA_1
    fireEvent.click(screen.getByTestId("drc-action-rollback-prev"));
    fireEvent.change(screen.getByTestId("drc-confirm-feedback"), {
      target: { value: "场馆周日闭馆，回退周六版" },
    });
    fireEvent.click(screen.getByTestId("drc-confirm-submit"));
    await waitFor(() => expect(submitDecision).toHaveBeenCalledTimes(2));
    expect(submitDecision).toHaveBeenLastCalledWith("d-reading-club-01", {
      action: "rollback",
      revision_id: "a-draft-1",
      attempt_id: "p1#j-writer#t1#attempt1",
      sha256: SHA_1,
      feedback: "场馆周日闭馆，回退周六版",
    });
  });

  it("blocks return submission until feedback is entered", () => {
    const stack = sampleStack();
    const submitDecision = vi.fn();
    render(
      <DeliverableReviewCard
        projectId="p123456abcdef"
        stack={stack}
        onSubmitDecision={submitDecision}
      />,
    );
    fireEvent.click(screen.getByTestId("drc-action-return"));
    const submitBtn = screen.getByTestId("drc-confirm-submit") as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);
    fireEvent.change(screen.getByTestId("drc-confirm-feedback"), {
      target: { value: "请补写签到地点" },
    });
    expect(submitBtn.disabled).toBe(false);
  });
});
