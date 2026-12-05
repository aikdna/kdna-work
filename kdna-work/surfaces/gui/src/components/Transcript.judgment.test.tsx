// Transcript — per-turn judgment attribution in the completed turn's sources.
//
// The honesty contract under test:
//   · the attribution rides the ANSWER of the turn that carried it, not the session;
//   · a turn that carried nothing renders NOTHING on its answer — no "无判断" placeholder,
//     no fallback to the activation ledger (a ledger-active asset that was never injected
//     into this engine must not be able to borrow the claim);
//   · the name is a real door into the session's 判断 view, and it hands over the asset id.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Transcript } from "./Transcript";
import { initI18n } from "../i18n";
import { __resetDeclaredScopeCache } from "../useKdnaDeclaredScope";
import * as api from "../api";
import type { Item } from "../types";

// Step 7 reads the asset's OWN declaration through two existing endpoints. Mocking the api
// module is what lets one test say "the capsule declares a role", the next "it declares
// nothing", and the third "the load failed" — the three cases the honesty contract turns on.
vi.mock("../api", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("../api")),
  getKdnaActivation: vi.fn(),
  kdnaLoad: vi.fn(),
}));

initI18n();
afterEach(cleanup);
beforeEach(() => {
  __resetDeclaredScopeCache();
  vi.clearAllMocks();
  // Default: an empty ledger. A test that wants a readable asset overrides both calls.
  vi.mocked(api.getKdnaActivation).mockResolvedValue({ assets: [], active_record: null } as never);
});

function renderTranscript(items: Item[], onOpenJudgment?: React.ComponentProps<typeof Transcript>["onOpenJudgment"]) {
  return render(
    <Transcript items={items} onApprove={() => {}} onOpenJudgment={onOpenJudgment} />,
  );
}

function openSources() {
  fireEvent.click(screen.getByTestId("completed-turn-process").querySelector("summary")!);
  fireEvent.click(screen.getByTestId("turn-process-sources").querySelector("summary")!);
}

const JUDGMENT = { asset_id: "kdna:contract-review", title: "契约评审私规", version: "1.2.0" };

describe("Transcript per-turn judgment attribution (D7 ①)", () => {
  it("the completed turn's sources keep the injected judgment, name, version and asset id", async () => {
    const onOpen = vi.fn();
    renderTranscript(
      [
        { kind: "user", text: "帮我审这份合同" },
        { kind: "assistant", text: "审完了。", kdna: JUDGMENT },
      ],
      onOpen,
    );

    expect(screen.queryByTestId("message-kdna")).toBeNull();
    openSources();
    const chip = screen.getByTestId("message-kdna");
    expect(chip.textContent).toContain("契约评审私规");
    expect(chip.textContent).toContain("v1.2.0");
    // The row is a button with a name, not a bare string: keyboard and screen-reader users
    // get the same statement the pixels make.
    expect(chip.getAttribute("aria-label")).toContain("契约评审私规");
    expect(chip.getAttribute("title")).toContain("1.2.0");

    chip.click();
    expect(onOpen).toHaveBeenCalledWith(JUDGMENT);
  });

  it("a turn that carried nothing leaves its answer bare — and no placeholder is invented", () => {
    renderTranscript([
      { kind: "user", text: "随口一问" },
      { kind: "assistant", text: "答。" },
    ]);

    expect(screen.queryByTestId("message-context")).toBeNull();
    expect(screen.queryByTestId("message-identity")).toBeNull();
    expect(screen.getByText("答。")).toBeTruthy();
    expect(screen.queryByTestId("message-kdna")).toBeNull();
  });

  it("opens the recorded citation directly from the second level of a completed turn", () => {
    const onOpenCitation = vi.fn();
    render(<Transcript onApprove={vi.fn()} onOpenCitation={onOpenCitation} items={[
      {kind:"user",text:"按规约核对"},
      {kind:"assistant",text:"核对完成。",readTrace:{ mode:"custom",assets:[{
        asset_id:"asset:contract",asset_version:"1.3.0",title:"契约规约",
        read_judgment_ids:["judgment:terms"],cited_judgment_ids:["judgment:terms"],
        unverified_citation_count:0,truncated_total:0,
      }] }},
    ]}/>);
    expect(screen.queryByTestId("read-trace-citation-card")).toBeNull();
    openSources();
    expect(screen.getByTestId("turn-read-trace").hasAttribute("open")).toBe(true);
    fireEvent.click(screen.getByTestId("read-trace-citation-card"));
    expect(onOpenCitation).toHaveBeenCalledWith({
      assetId:"asset:contract",version:"1.3.0",judgmentId:"judgment:terms",title:"契约规约",
    });
  });

  it("attribution is PER ANSWER: a later quiet turn does not inherit the earlier turn's judgment", () => {
    renderTranscript([
      { kind: "user", text: "按判断来做" },
      { kind: "assistant", text: "带了判断的这一轮。", kdna: JUDGMENT },
      { kind: "user", text: "再随口一问" },
      { kind: "assistant", text: "没带判断的这一轮。" },
    ]);

    openSources();
    const chips = screen.getAllByTestId("message-kdna");
    expect(chips).toHaveLength(1);
    const answers = screen.getAllByTestId("assistant-answer");
    expect(answers[0].closest(".completed-turn")!.contains(chips[0])).toBe(true);
    expect(answers[1].closest(".completed-turn")!.contains(chips[0])).toBe(false);
  });

  it("falls back to the asset id when the payload carries no title, and stays silent when it carries neither", () => {
    renderTranscript([
      { kind: "assistant", text: "a", kdna: { asset_id: "kdna:x", title: "", version: null } },
      { kind: "assistant", text: "b", kdna: { asset_id: null, title: "", version: null } },
    ]);

    const chips = screen.getAllByTestId("message-kdna");
    expect(chips).toHaveLength(1);
    expect(chips[0].textContent).toContain("kdna:x");
  });

  it("keeps the recorded judgment when its asset id is missing", () => {
    const onOpen = vi.fn();
    const judgment = { ...JUDGMENT, asset_id: null };
    const { unmount } = renderTranscript(
      [{ kind: "assistant", text: "c", kdna: judgment }],
      onOpen,
    );
    screen.getByTestId("message-kdna").click();
    expect(onOpen).toHaveBeenCalledWith(judgment);

    // No callback wired (e.g. a read-only host): the chip still renders and clicking is inert.
    unmount();
    renderTranscript([{ kind: "assistant", text: "d", kdna: JUDGMENT }]);
    expect(() => screen.getByTestId("message-kdna").click()).not.toThrow();
  });
});

// ── Step 7 / D7 ① (second half): the scope the ASSET declares about itself ───────────────────
// The row must never speak for the asset. Three cases, and the middle and last ones are the
// ones that matter: silence, not a placeholder.
describe("Transcript — the asset's own declared scope (D7 ① step 7)", () => {
  const LEDGER = {
    path: "/ws/contract-review.kdna",
    name: "契约评审私规",
    asset_id: "kdna:contract-review",
    version: "1.2.0",
    state: "active" as const,
  };

  function capsuleWith(role: unknown) {
    return {
      ok: true,
      engine: "python-core",
      capsule: {
        asset: { asset_id: "kdna:contract-review", version: "1.2.0" },
        context: { judgment_role: role },
      },
    };
  }

  it("shows the acts_as / does_not_act_as / responsibility the capsule declares", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ assets: [LEDGER], active_record: LEDGER } as never);
    vi.mocked(api.kdnaLoad).mockResolvedValue(
      capsuleWith({
        acts_as: "资深合同审阅人，先看风险再看措辞",
        does_not_act_as: "不提供法律意见，也不代签",
        responsibility: "对风险条款负责",
      }) as never,
    );

    renderTranscript([{ kind: "assistant", text: "审完了。", kdna: JUDGMENT }]);
    const scope = await screen.findByTestId("message-kdna-scope");
    expect(scope.textContent).toContain("资深合同审阅人，先看风险再看措辞");
    expect(scope.textContent).toContain("不提供法律意见，也不代签");
    expect(scope.textContent).toContain("对风险条款负责");
    // The panel says WHOSE declaration it is — it must not read as our verdict on the asset.
    expect(scope.textContent).toContain("自己声明的作用范围");
    expect(scope.textContent).toContain("契约评审私规");
    // The chip's own length is untouched: the declaration is its description, not its name.
    expect(screen.getByTestId("message-kdna").textContent).not.toContain("资深合同审阅人");
    expect(screen.getByTestId("message-kdna").getAttribute("aria-describedby")).toBe(scope.id);
    // It loaded the LEDGER's path, and only once — the declaration is not a per-turn fact.
    expect(vi.mocked(api.kdnaLoad)).toHaveBeenCalledWith("/ws/contract-review.kdna");
    expect(vi.mocked(api.kdnaLoad)).toHaveBeenCalledTimes(1);
  });

  it("renders no scope entry at all when the capsule declares no judgment_role", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ assets: [LEDGER], active_record: LEDGER } as never);
    vi.mocked(api.kdnaLoad).mockResolvedValue(capsuleWith(null) as never);

    renderTranscript([{ kind: "assistant", text: "审完了。", kdna: JUDGMENT }]);
    // The chip is still there — only the declaration is absent.
    expect(screen.getByTestId("message-kdna")).toBeTruthy();
    await waitFor(() => expect(vi.mocked(api.kdnaLoad)).toHaveBeenCalled());
    expect(screen.queryByTestId("message-kdna-scope")).toBeNull();
    expect(screen.getByTestId("message-kdna").hasAttribute("aria-describedby")).toBe(false);
    // …and no "no declaration" placeholder was invented in its place.
    expect(document.body.textContent).not.toContain("作用范围");
  });

  it("shows nothing — and does not break the page — when the load fails or the asset is gone", async () => {
    // (a) the ledger does not know this asset id at all → no load is even attempted.
    renderTranscript([{ kind: "assistant", text: "a", kdna: JUDGMENT }]);
    await waitFor(() => expect(vi.mocked(api.getKdnaActivation)).toHaveBeenCalled());
    expect(vi.mocked(api.kdnaLoad)).not.toHaveBeenCalled();
    expect(screen.queryByTestId("message-kdna-scope")).toBeNull();
    cleanup();

    // (b) the asset resolves but loading it fails (missing file, bad container, protected).
    __resetDeclaredScopeCache();
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ assets: [LEDGER], active_record: LEDGER } as never);
    vi.mocked(api.kdnaLoad).mockResolvedValue({ ok: false, error: "File not found" } as never);
    renderTranscript([{ kind: "assistant", text: "b", kdna: JUDGMENT }]);
    await waitFor(() => expect(vi.mocked(api.kdnaLoad)).toHaveBeenCalled());
    expect(screen.queryByTestId("message-kdna-scope")).toBeNull();
    expect(screen.getByTestId("message-kdna")).toBeTruthy();
    cleanup();

    // (c) the path resolves to a DIFFERENT asset (a swapped or renamed file): a path is not proof.
    __resetDeclaredScopeCache();
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ assets: [LEDGER], active_record: LEDGER } as never);
    vi.mocked(api.kdnaLoad).mockResolvedValue({
      ok: true,
      capsule: {
        asset: { asset_id: "kdna:something-else", version: "1.2.0" },
        context: { judgment_role: { acts_as: "别人的声明" } },
      },
    } as never);
    renderTranscript([{ kind: "assistant", text: "c", kdna: JUDGMENT }]);
    await waitFor(() => expect(vi.mocked(api.kdnaLoad)).toHaveBeenCalled());
    expect(screen.queryByTestId("message-kdna-scope")).toBeNull();
    expect(document.body.textContent).not.toContain("别人的声明");
    cleanup();

    // (d) the ledger read itself throws (offline sidecar): the turn's chip survives, silently.
    __resetDeclaredScopeCache();
    vi.mocked(api.getKdnaActivation).mockRejectedValue(new Error("offline"));
    renderTranscript([{ kind: "assistant", text: "d", kdna: JUDGMENT }]);
    await waitFor(() => expect(vi.mocked(api.getKdnaActivation)).toHaveBeenCalled());
    expect(screen.getByTestId("message-kdna")).toBeTruthy();
    expect(screen.queryByTestId("message-kdna-scope")).toBeNull();
  });

  it("does not read the asset at all on a turn that carried no judgment identity", async () => {
    renderTranscript([{ kind: "assistant", text: "随口一问的答案。" }]);
    expect(screen.queryByTestId("message-kdna")).toBeNull();
    expect(vi.mocked(api.getKdnaActivation)).not.toHaveBeenCalled();
    expect(vi.mocked(api.kdnaLoad)).not.toHaveBeenCalled();
  });

  it("reads each asset once, even across several answers in the same conversation", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ assets: [LEDGER], active_record: LEDGER } as never);
    vi.mocked(api.kdnaLoad).mockResolvedValue(capsuleWith({ acts_as: "只读一次" }) as never);

    renderTranscript([
      { kind: "assistant", text: "一", kdna: JUDGMENT },
      { kind: "assistant", text: "二", kdna: JUDGMENT },
      { kind: "assistant", text: "三", kdna: JUDGMENT },
    ]);
    await waitFor(() => expect(screen.getAllByTestId("message-kdna-scope")).toHaveLength(3));
    expect(vi.mocked(api.kdnaLoad)).toHaveBeenCalledTimes(1);
  });
});

describe("Transcript clickable Soul KDNA attribution popover (Phase B)", () => {
  it("renders clickable Soul pill with topic popover, jump-to-topic CTA, and session mute toggle", () => {
    const onOpenSoulTopic = vi.fn();
    const onToggleSoulMuted = vi.fn();
    render(
      <Transcript
        items={[
          { kind: "user", text: "帮我评估一下这两个方案" },
          {
            kind: "assistant",
            text: "建议优先选可逆的小步方案。",
            personalContextTrace: {
              memory_count: 1,
              memory_ids: ["mem-1"],
              soul_active: true,
              soul_topic_count: 2,
              soul_topics: [
                {
                  topic_id: "topic-1",
                  title: "面对不确定方案时如何做取舍？",
                  judgment_count: 2,
                  summary: "优先选可逆、能快速证伪的小步方案。",
                },
                {
                  topic_id: "topic-2",
                  title: "评审他人交付物时先看什么？",
                  judgment_count: 1,
                },
              ],
              ephemeral: false,
            },
          },
        ]}
        onApprove={() => {}}
        onOpenSoulTopic={onOpenSoulTopic}
        soulMuted={false}
        onToggleSoulMuted={onToggleSoulMuted}
      />,
    );

    openSources();
    const soulPill = screen.getByTestId("trace-pill-soul");
    expect(soulPill.tagName).toBe("BUTTON");
    expect(soulPill.textContent).toContain("灵魂参考 · 2 条");
    expect(screen.queryByTestId("soul-attribution-popover")).toBeNull();

    fireEvent.click(soulPill);
    const popover = screen.getByTestId("soul-attribution-popover");
    expect(popover.textContent).toContain("面对不确定方案时如何做取舍？");
    expect(popover.textContent).toContain("优先选可逆、能快速证伪的小步方案。");
    expect(popover.textContent).toContain("评审他人交付物时先看什么？");

    const viewBtns = screen.getAllByTestId("soul-attribution-view-topic");
    expect(viewBtns).toHaveLength(2);
    fireEvent.click(viewBtns[0]);
    expect(onOpenSoulTopic).toHaveBeenCalledWith("topic-1");

    // Reopen popover and click mute session
    fireEvent.click(soulPill);
    const muteBtn = screen.getByTestId("soul-attribution-mute-session");
    expect(muteBtn.textContent).toContain("本会话静默灵魂");
    fireEvent.click(muteBtn);
    expect(onToggleSoulMuted).toHaveBeenCalledTimes(1);
  });

  it("gracefully falls back when soul_topics is empty on legacy traces", () => {
    const onOpenSoulTopic = vi.fn();
    render(
      <Transcript
        items={[
          {
            kind: "assistant",
            text: "已参考旧版轨迹。",
            personalContextTrace: {
              memory_count: 0,
              memory_ids: [],
              soul_active: true,
              soul_topic_count: 0,
              ephemeral: false,
            },
          },
        ]}
        onApprove={() => {}}
        onOpenSoulTopic={onOpenSoulTopic}
      />,
    );

    const soulPill = screen.getByTestId("trace-pill-soul");
    expect(soulPill.textContent).toContain("已参考灵魂 KDNA");
    fireEvent.click(soulPill);
    fireEvent.click(screen.getByTestId("soul-attribution-view-topic"));
    expect(onOpenSoulTopic).toHaveBeenCalledWith(null);
  });
});
