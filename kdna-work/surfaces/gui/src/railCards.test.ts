// 批次 3 后半单测：③ 卡序（定稿 §三）＋ ⑭ 第二张卡形态 ＋ **每个旧视图的去处**。
import { describe, expect, it } from "vitest";
import { LEGACY_RAIL_VIEW_HOME, OWNER_PENDING_VIEWS, RAIL_CARD_KEYS, RAIL_CARD_ORDER, panelCardsOf, secondCardOf, visibleRailCards } from "./railCards";
import { RAIL_VIEWS } from "./components/RightRail";

describe("③ 右栏卡序（定稿 §三逐字：等你一句话 → 任务清单 → 产物 → 底部输入框）", () => {
  it("卡序＝ 等你一句话 → 任务清单 → **进度（项目级）** → 产物 →（更多）", () => {
    // **F-10 ②（Owner 口径 #3，2026-09-27）**：面板多一张**项目级**卡——它与「本轮行」（内容区）
    // **不是同一件事**（那张卡说整个项目的进度），所以插在"任务清单"之后、"产物"之前。
    expect(RAIL_CARD_ORDER).toEqual(["awaiting", "tasks", "progress", "artifacts", "more"]);
  });
  it("**有事才出第一张**：没有待回应 ⇒ 第一张卡不出现；有 ⇒ 出现", () => {
    expect(visibleRailCards({ awaiting: 0 })).toEqual(["tasks", "progress", "artifacts", "more"]);
    expect(visibleRailCards({ awaiting: 2 })).toEqual(["awaiting", "tasks", "progress", "artifacts", "more"]);
  });
  it("卡标题：三条取自甲 §三（新词条），容器复用既有 rail.more", () => {
    expect(RAIL_CARD_KEYS.awaiting).toBe("rail.cardAwaiting");
    expect(RAIL_CARD_KEYS.tasks).toBe("rail.cardTasks");
    // 新的那张**复用既有词条** `rail.progress`（＝最右那一面的标题「进度」）⇒ 零新文案。
    expect(RAIL_CARD_KEYS.progress).toBe("rail.progress");
    expect(RAIL_CARD_KEYS.artifacts).toBe("rail.cardArtifacts");
    expect(RAIL_CARD_KEYS.more).toBe("rail.more");
  });
});

describe("⑭ 第二张卡：负责人＝全局看板／员工＝他手上的活（同一时刻只有一种形态）", () => {
  it("负责人 ⇒ 看板；员工 ⇒ 他手上的活；未知不默认看板", () => {
    expect(secondCardOf("coordinator")).toEqual({ id: "tasks", form: "board" });
    expect(secondCardOf("employee")).toEqual({ id: "tasks", form: "own-tasks" });
    expect(secondCardOf(undefined)).toEqual({ id: "tasks", form: "own-tasks" });
  });
});

describe("③ 旧标签页的去处（逐条；不许「移出即消失」）", () => {
  it("右栏今天每个视图都有去处，且**没有一个是「没有去处」**", () => {
    for (const v of RAIL_VIEWS) expect(LEGACY_RAIL_VIEW_HOME[v], v).toBeTruthy();
  });
  it("产物 → 产物卡；**权限/授权记录（review＝AccessSection）→ 身份浮层**（仍可到达）", () => {
    expect(LEGACY_RAIL_VIEW_HOME.artifacts).toBe("artifacts");
    expect(LEGACY_RAIL_VIEW_HOME.review).toBe("identity-overlay");
  });
  it("其余五个视图**要取舍/会改用户可见语义** ⇒ 标「待 Owner 裁」（列得出来、不自己拍）", () => {
    expect(OWNER_PENDING_VIEWS).toEqual(["files", "kdna", "plan", "terminal", "browser"]);
    for (const v of OWNER_PENDING_VIEWS) expect(LEGACY_RAIL_VIEW_HOME[v]).toBe("more");
  });
  it("**没有任何视图落在「没有去处」**：取值只有三个合法去处", () => {
    const homes = new Set(Object.values(LEGACY_RAIL_VIEW_HOME));
    expect([...homes].sort()).toEqual(["artifacts", "identity-overlay", "more"]);
  });
});

// **V run95（2026-09-27）· "单测绿、屏上不可达"这条形状**：看板的分支在 `subject==="coordinator"`，
// 而「任务」卡曾被过滤成**只给员工** ⇒ 卡与目标不在同一个主题上，负责人面上**永远点不到看板**。
// 现在过滤收进 `panelCardsOf`：**两个主题都给「任务」卡**（形态另由 `secondCardFormOf` 决定）。
describe("V run95：面板卡过滤与看板分支必须同主题（运行面可达）", () => {
  it("有项目载荷 ⇒ **负责人面也有「任务」卡**（＝看板那一格），员工面同样有", () => {
    expect(panelCardsOf({ awaiting: 0, hasDetail: true })).toEqual(["tasks", "progress", "artifacts"]);
    expect(panelCardsOf({ awaiting: 2, hasDetail: true })).toEqual(["awaiting", "tasks", "progress", "artifacts"]);
  });

  it("**注入式自测（必红）**：把主题条件加回过滤里 ⇒ 这条断言必红", () => {
    // 模拟"改回不一致的主题过滤"：只有员工才给「任务」卡。
    const subjectFiltered = (subject: "coordinator" | "employee", hasDetail: boolean) =>
      panelCardsOf({ awaiting: 0, hasDetail }).filter((card) => card !== "tasks" || subject === "employee");
    // 负责人面 ⇒ 「任务」卡（看板）被吞掉 ⇒ 与上面那条绿断言矛盾 ⇒ 必红。
    expect(subjectFiltered("coordinator", true)).not.toContain("tasks");
    expect(() => expect(subjectFiltered("coordinator", true)).toEqual(panelCardsOf({ awaiting: 0, hasDetail: true }))).toThrow();
    // 而**真实实现**两个主题都给 ⇒ 绿。
    expect(panelCardsOf({ awaiting: 0, hasDetail: true })).toContain("tasks");
  });
});


it("the lead's task board already contains the project summary", () => {
  expect(panelCardsOf({awaiting:0,hasDetail:true,subject:"coordinator"})).toEqual(["tasks","artifacts"]);
  expect(panelCardsOf({awaiting:0,hasDetail:true,subject:"employee"})).toContain("progress");
});
