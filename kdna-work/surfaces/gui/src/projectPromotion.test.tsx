// 批次 2 单测：立项弹窗（④/⑩）——两个动作的字面、**默认＝只创建**、以及"默认两段式"的语义。
// 判据来源：定稿 §四／§9.2；规格 §1.4／§1.7。
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { initI18n } from "./i18n";
import { DEFAULT_PROMOTION_CHOICE, PromotionDialog, promotionRuns, promotionViewOf } from "./projectPromotion";
initI18n();
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const draft = {
  id: "plan-1",
  requirement: "开发 5 门课程",
  title: "开发 5 门课程",
  goal: "把 5 门课都做出来",
  owner: "总指挥",
  roles: [{ id: "designer", title: "课程设计师" }, { id: "writer", title: "撰稿" }],
  stages: [{ title: "体系设计", role: "课程设计师", criteria: ["c-no-placeholder"] }],
  acceptance: ["每门课都有讲义与练习册"],
};

describe("promotionViewOf —— 弹窗摆出的五样（名字／目标／人／角色／判据）", () => {
  it("五样都从计划草稿的既有字段来", () => {
    expect(promotionViewOf(draft)).toEqual({
      name: "开发 5 门课程",
      goal: "把 5 门课都做出来",
      owner: "总指挥",
      roles: ["课程设计师", "撰稿"],
      criteria: ["每门课都有讲义与练习册"],
    });
  });
  it("没有草稿时给空白（不伪造一项）", () => {
    expect(promotionViewOf(undefined)).toEqual({ name: "", goal: "", owner: "", roles: [], criteria: [] });
  });
});

describe("默认两段式（⑩）", () => {
  it("**默认＝只创建**", () => expect(DEFAULT_PROMOTION_CHOICE).toBe("create"));
  it("只有显式选'创建并运行'才合并（promotionRuns）", () => {
    expect(promotionRuns("create")).toBe(false);
    expect(promotionRuns("create-and-run")).toBe(true);
  });
});

describe("PromotionDialog —— 两个动作的字面与默认选中项", () => {
  it("两个动作都在，且**默认选中'只创建'**（aria-pressed）", () => {
    render(<PromotionDialog open view={promotionViewOf(draft)} choice={DEFAULT_PROMOTION_CHOICE}
      onChoice={() => {}} onConfirm={() => {}} onClose={() => {}} />);
    const only = screen.getByTestId("promote-choice-create");
    const run = screen.getByTestId("promote-choice-create-and-run");
    expect(only.textContent).toBe("只创建");
    expect(run.textContent).toBe("创建并运行");
    expect(only.getAttribute("aria-pressed")).toBe("true");
    expect(run.getAttribute("aria-pressed")).toBe("false");
    // 默认那一条的后果说明：先立住、不派活
    expect(screen.getByTestId("promote-hint").textContent).toContain("不派活");
  });

  it("让用户改选'创建并运行' ⇒ 选择冒上去（由上层持有），说明也跟着换", () => {
    const picked: string[] = [];
    const view = render(<PromotionDialog open view={promotionViewOf(draft)} choice="create"
      onChoice={(c) => picked.push(c)} onConfirm={() => {}} onClose={() => {}} />);
    fireEvent.click(screen.getByTestId("promote-choice-create-and-run"));
    expect(picked).toEqual(["create-and-run"]);
    view.rerender(<PromotionDialog open view={promotionViewOf(draft)} choice="create-and-run"
      onChoice={(c) => picked.push(c)} onConfirm={() => {}} onClose={() => {}} />);
    expect(screen.getByTestId("promote-hint").textContent).toContain("开工");
  });

  it("关闭时不渲染（没打开就没有那张卡）", () => {
    const { container } = render(<PromotionDialog open={false} view={promotionViewOf(draft)} choice="create"
      onChoice={() => {}} onConfirm={() => {}} onClose={() => {}} />);
    expect(container.querySelector('[data-testid="promote-dialog"]')).toBeNull();
  });
});


it("keeps promotion modal focus bounded and returns to the original entry on Escape", () => {
  function Scene() {
    const [open,setOpen] = useState(false);
    return <div><button onClick={() => setOpen(true)}>Promote task</button>
      <PromotionDialog open={open} view={promotionViewOf(draft)} choice="create" onChoice={() => {}} onConfirm={() => {}} onClose={() => setOpen(false)}/></div>;
  }
  vi.spyOn(HTMLElement.prototype,"getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  render(<Scene/>); const trigger = screen.getByText("Promote task"); trigger.focus(); fireEvent.click(trigger);
  const dialog = screen.getByTestId("promote-dialog");
  expect(dialog.getAttribute("aria-modal")).toBe("true");
  expect(dialog.contains(document.activeElement)).toBe(true);
  fireEvent.keyDown(document.activeElement!,{key:"Escape"});
  expect(screen.queryByTestId("promote-dialog")).toBeNull(); expect(document.activeElement).toBe(trigger);
});
