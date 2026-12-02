// 批次 3 后半 · ③ 右栏＝**卡序**（定稿 §三）＋ ⑭ 看板＝**第二张卡的形态**。
//
// 本文件先把**卡序**与**每个旧视图的去处**钉成可核数据（纯函数，无 JSX）：
//   · 卡序＝ **等你一句话 → 任务清单 → 产物 →（更多）**（甲 §三 逐字：右栏顺序＝
//     `等你一句话 → 任务清单 → 产物 → 底部输入框`；**"有事才出第一张"**＝第一张卡只在有事时出现）；
//   · **第二张卡按"当前对象"换形态**：负责人＝**全局看板**／员工＝**他手上的活**（复用
//     `projectBoard.ts: secondCardFormOf`，**同一条语义，不写第二套**）；
//   · **旧标签页的去处**逐条写死：能按"收进产物卡／更多"机械安置的安置；**`review`
//     （`AccessSection`＝权限/授权记录）去身份浮层**（它必须仍可到达，只是不在右栏）；
//     **`files/kdna/plan/terminal/browser` 的取舍属"改用户可见语义"⇒ 标 `owner-pending`**，
//     **本线不自己拍**。
// 卡标题词条：三条取自**甲 §三 逐字**（新），容器复用**既有** `rail.more`。
import { secondCardFormOf, type SecondCardForm } from "./projectBoard";
import type { RailViewId } from "./components/RightRail";

export type RailCardId = "awaiting" | "tasks" | "progress" | "artifacts" | "more";

/** 甲 §三 的顺序（**输入框不在这张表里**：它在右栏底部，是常驻件，不是"卡"）。 */
/** **F-10 ②（Owner 口径 #3，2026-09-27）**：面板多一张**项目级**卡（`progress`）——它与
 *  「本轮行」（内容区）**不是同一件事**：这张卡说的是**整个项目**的进度（既有 `projectBoardOf`
 *  的四个计数），那一条说的是**本轮**的 `todo`。 */
export const RAIL_CARD_ORDER: RailCardId[] = ["awaiting", "tasks", "progress", "artifacts", "more"];

/** 卡标题 → i18n 键。`more` **复用既有** `rail.more`（零新增）。 */
export const RAIL_CARD_KEYS: Record<RailCardId, string> = {
  awaiting: "rail.cardAwaiting",
  tasks: "rail.cardTasks",
  /** **复用既有词条** `rail.progress`（＝最右那一面的标题「进度」）——零新文案。 */
  progress: "rail.progress",
  artifacts: "rail.cardArtifacts",
  more: "rail.more",
};

/** **有事才出第一张**（甲 §三 括注）：没有待回应 ⇒ 第一张卡不出现。 */
export function visibleRailCards(input: { awaiting: number }): RailCardId[] {
  return RAIL_CARD_ORDER.filter((id) => id !== "awaiting" || input.awaiting > 0);
}

/**
 * **面板实际画哪几张卡**（唯一一处过滤；V run95 的"看板在运行界面不可达"就是这里错了）。
 *
 * 改前：`card !== "tasks" || (!!detail && subject === "employee")` —— 把「任务」卡**只留给员工**，
 * 而看板分支要求 `subject === "coordinator"` ⇒ **卡与目标不在同一个主题上**，屏上永远点不到看板
 * （单测只钉了 `rail-door-project`，所以"单测绿、屏上不可达"）。
 * 改后：**两个主题都给「任务」卡**（因为有 `detail` 时它总有个形态：负责人＝看板／员工＝他手上的活，
 * 由 `projectBoard.secondCardFormOf` 决定，**不在这里判主题**）⇒ 卡片主题与分支主题从此一致。
 */
export function panelCardsOf(input: { awaiting: number; hasDetail: boolean; subject?: "coordinator" | "employee" }): RailCardId[] {
  return visibleRailCards({ awaiting: input.awaiting })
    .filter((card) => card !== "more")
    .filter((card) => card !== "tasks" || input.hasDetail)
    .filter((card) => card !== "progress" || input.subject !== "coordinator");
}

/** 第二张卡的形态（与 ⑭ 同一条判定：负责人＝看板／员工＝own-tasks）。 */
export function secondCardOf(subject: "coordinator" | "employee" | undefined): { id: "tasks"; form: SecondCardForm } {
  return { id: "tasks", form: secondCardFormOf(subject) };
}

/** 旧标签页各自去哪：`artifacts`→产物卡；`files/kdna/plan/terminal/browser`→更多（**取舍待 Owner 裁**）；`review`→身份浮层。 */
export type RailViewHome = "artifacts" | "more" | "identity-overlay";

export const LEGACY_RAIL_VIEW_HOME: Record<RailViewId, RailViewHome> = {
  // 「项目」这一面是 Owner 23:2x 新加的**显示区**面（项目详情显示在右边，不再另开一整页）。
  project: "more",
  preview: "more",
  artifacts: "artifacts",
  files: "more",
  kdna: "more",
  plan: "more",
  terminal: "more",
  browser: "more",
  review: "identity-overlay",
};

/** 哪些去处**改了用户可见语义/要做取舍** ⇒ 标"待 Owner 裁"（本线不自己拍）。 */
export const OWNER_PENDING_VIEWS: RailViewId[] = ["files", "kdna", "plan", "terminal", "browser"];
