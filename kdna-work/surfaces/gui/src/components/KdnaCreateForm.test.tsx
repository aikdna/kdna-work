import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { KdnaCreateForm } from "./KdnaCreateForm";
import { initI18n } from "../i18n";

initI18n(); // ensure i18next is initialized (zh default) so t() resolves real strings

// Wave 2 (create-side cold start): the natural-language intent box drafts a
// structured prefill via /v1/kdna/create/draft; every field stays editable;
// the draft is honestly labelled (AI 生成 vs 模板脚手架); a successful create
// offers one-click activation.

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

const LLM_DRAFT = {
  ok: true,
  ai_generated: true,
  source: "llm",
  draft: {
    asset_id: "kdna:team:code-review",
    title: "代码评审判断",
    summary: "帮团队决定代码是否合并",
    highest_question: "这段代码应该合并进主干吗？",
    axioms: [
      { one_sentence: "正确性优先于巧妙性", full_statement: "宁可要明显正确的实现", applies_when: ["评审算法"] },
      { one_sentence: "安全漏洞不能换性能" },
    ],
    boundaries: ["不做系统级架构决策"],
    value_order: ["正确性", "安全", "可读性"],
    judgment_role: { acts_as: "资深工程师", does_not_act_as: "linter" },
    keywords: ["code-review", "合并"],
  },
};

function fillIntent(text = "帮团队做代码评审取舍") {
  const box = screen.getByPlaceholderText(/帮我团队做代码评审取舍/);
  fireEvent.change(box, { target: { value: text } });
  return box;
}

afterEach(() => {
  cleanup();
  // Parity with every other fetch-stubbing test file (GoalsView/PersonaView):
  // the global fetch stub must not leak into the next test. A leaked stub left
  // the previous test's in-flight microtasks resolving against the next test's
  // mock, starving the next render under runner load.
  vi.unstubAllGlobals();
});

describe("KdnaCreateForm — Wave 2 draft prefill", () => {
  it("生成草稿 → 字段被预填且标注 AI 生成", async () => {
    stubFetch([{ match: "/v1/kdna/create/draft", method: "POST", json: LLM_DRAFT }]);
    render(<KdnaCreateForm onCreated={() => {}} onClose={() => {}} />);

    fillIntent();
    fireEvent.click(screen.getByText("生成草稿"));

    await waitFor(() =>
      expect(screen.getByDisplayValue("kdna:team:code-review")).toBeTruthy(),
    );
    expect(screen.getByDisplayValue("代码评审判断")).toBeTruthy();
    expect(screen.getByDisplayValue("这段代码应该合并进主干吗？")).toBeTruthy();
    expect(screen.getByDisplayValue("正确性优先于巧妙性")).toBeTruthy();
    expect(screen.getByDisplayValue("安全漏洞不能换性能")).toBeTruthy();
    expect(screen.getByText("AI 生成，请审阅")).toBeTruthy();
  });

  it("模板降级 → 标注 模板脚手架 而非 AI", async () => {
    stubFetch([
      {
        match: "/v1/kdna/create/draft",
        method: "POST",
        json: {
          ok: true,
          ai_generated: true,
          source: "template",
          note: "no LLM configured",
          draft: { asset_id: "kdna:my:x", title: "我的判断", axioms: [{ one_sentence: " scaffold " }] },
        },
      },
    ]);
    render(<KdnaCreateForm onCreated={() => {}} onClose={() => {}} />);
    fillIntent();
    fireEvent.click(screen.getByText("生成草稿"));
    await waitFor(() => expect(screen.getByText(/模板脚手架/)).toBeTruthy());
    expect(screen.queryByText("AI 生成，请审阅")).toBeNull();
  });

  it("起草失败 → 显示错误，不预填", async () => {
    stubFetch([
      { match: "/v1/kdna/create/draft", method: "POST", json: { ok: false, error: "intent is required" } },
    ]);
    render(<KdnaCreateForm onCreated={() => {}} onClose={() => {}} />);
    fillIntent();
    fireEvent.click(screen.getByText("生成草稿"));
    await waitFor(() => expect(screen.getByText("intent is required")).toBeTruthy());
  });

  it("创建成功 → 出现 立即激活，点击后调用 activate 并显示已激活", async () => {
    const calls = stubFetch([
      { match: "/v1/kdna/create/draft", method: "POST", json: LLM_DRAFT },
      {
        match: "/v1/kdna/create",
        method: "POST",
        json: { ok: true, asset_id: "kdna:team:code-review", version: "0.1.0", path: "/ws/kdna:team:code-review.kdna", digest: "sha256:x" },
      },
      { match: "/v1/kdna/activate", method: "POST", json: { ok: true } },
    ]);
    render(<KdnaCreateForm onCreated={() => {}} onClose={() => {}} />);

    fillIntent();
    fireEvent.click(screen.getByText("生成草稿"));
    await waitFor(() => screen.getByDisplayValue("kdna:team:code-review"));

    fireEvent.click(screen.getByText("创建资产"));
    // W6.4 export gate: creation now requires the final human review step.
    await waitFor(() => screen.getByText("确认创建"));
    fireEvent.click(screen.getByText("确认创建"));
    await waitFor(() => screen.getByText("立即激活"));

    fireEvent.click(screen.getByText("立即激活"));
    await waitFor(() => expect(screen.getByText(/已激活/)).toBeTruthy());

    const activate = calls.find((c) => c.url.includes("/v1/kdna/activate"));
    expect(activate?.body.asset).toBe("/ws/kdna:team:code-review.kdna");
    expect(activate?.body.confirmed).toBe(true);
  });

  it("W6.4 导出门：点击创建资产先进入最终审阅，未确认前不调用 create", async () => {
    const calls = stubFetch([
      { match: "/v1/kdna/create/draft", method: "POST", json: LLM_DRAFT },
      { match: "/v1/kdna/create", method: "POST", json: { ok: true, path: "/ws/x.kdna" } },
    ]);
    render(<KdnaCreateForm onCreated={() => {}} onClose={() => {}} />);
    fillIntent();
    fireEvent.click(screen.getByText("生成草稿"));
    await waitFor(() => screen.getByDisplayValue("kdna:team:code-review"));

    fireEvent.click(screen.getByText("创建资产"));
    await waitFor(() => screen.getByText("创建前最终审阅"));
    // Human Lock: no creation request until the human explicitly confirms.
    expect(calls.find((c) => c.url.includes("/v1/kdna/create") && !c.url.includes("draft"))).toBeUndefined();
    // Provenance: hand-edited/draft content is labelled in the review.
    expect(screen.getAllByText(/人工填写|AI 起草|访谈补全/).length).toBeGreaterThan(0);

    // Back to edit closes the gate without creating.
    fireEvent.click(screen.getByText("返回修改"));
    await waitFor(() => screen.getByText("创建资产"));
    expect(calls.find((c) => c.url.includes("/v1/kdna/create") && !c.url.includes("draft"))).toBeUndefined();
  });

  it("激活失败 → 显示错误，授权闸门不自动重试", async () => {
    stubFetch([
      { match: "/v1/kdna/create/draft", method: "POST", json: LLM_DRAFT },
      {
        match: "/v1/kdna/create",
        method: "POST",
        json: { ok: true, asset_id: "kdna:team:code-review", version: "0.1.0", path: "/ws/x.kdna" },
      },
      { match: "/v1/kdna/activate", method: "POST", json: { ok: false, error: "no workspace configured" } },
    ]);
    render(<KdnaCreateForm onCreated={() => {}} onClose={() => {}} />);
    fillIntent();
    fireEvent.click(screen.getByText("生成草稿"));
    await waitFor(() => screen.getByDisplayValue("kdna:team:code-review"));
    fireEvent.click(screen.getByText("创建资产"));
    // W6.4 export gate: creation now requires the final human review step.
    await waitFor(() => screen.getByText("确认创建"));
    fireEvent.click(screen.getByText("确认创建"));
    await waitFor(() => screen.getByText("立即激活"));
    fireEvent.click(screen.getByText("立即激活"));
    await waitFor(() => expect(screen.getByText("no workspace configured")).toBeTruthy());
    expect(screen.queryByText(/已激活/)).toBeNull();
  });
});
