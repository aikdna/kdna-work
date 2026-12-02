// 批次 3 收尾 · ③ **底部输入框两处挂载**（定稿 §三；规格 §1.3）的**模型层**。
//
// 定稿 §三 逐字：「**输入框**：默认在**右栏底部**（可切"底部通栏"）；语义＝**只发给当前这个人**。」
// 本文件只钉**可核的三件事**（渲染那一半见回报"下一件从哪一行起"）：
//   ① **默认＝右栏底部**（`DEFAULT_COMPOSER_DOCK`）；
//   ② **两处互斥**：任一时刻**恰好一处**是输入框的家（`composerDockCounts` 恒为 0/1）；
//   ③ **不许"输入框消失"**：右栏不活（例如 code 人格的会话面）时，家**落回底部通栏**，
//      而不是留一个没处可挂的输入框（`composerDockSlot`）。
// ⚠️ 词条（"右栏底部"／"底部通栏"／"只发给当前这个人"）**本趟不落**——它们随渲染那一半一起进，
// 且**逐字来自甲 §三**；本趟不落渲染 ⇒ **不留未引用的新键**（否则 i18n 棘轮会记"新增零引用键"）。

export type ComposerDock = "rail" | "full";

/**
 * **Owner 更正（2026-09-26 19:xx；落定稿 §十四，效力高于 §三 字面）**：右栏形态（含"输入框在
 * 右栏底部"）**只适用于【员工界面／对象视图】**；**普通会话一律不动**（输入框固定在内容区底部）。
 * ⇒ **全局默认改回内容区底部**；"可切右栏"是**那一种视图**的选项。
 */
export const DEFAULT_COMPOSER_DOCK: ComposerDock = "full";

/** 当前这条会话面是哪一种：`employee`＝**员工界面／对象视图**（以员工或项目负责人为对象的会话）。
 *  **入口已接**（点项目／点一条活 ⇒ `setSurface("employee")`，见 `App.tsx` 的 `onOpenProject`）；
 *  面值在 `App.tsx` 的 `rawSurface` 上、下游读归一后的 `surface`。`object`（等价别名）／`ordinary`＝普通会话。 */
export type ComposerSurface = "object" | "ordinary" | "employee";

/**
 * **唯一门槛（单一来源；渲染处不许分叉）**：这条会话面是不是【员工界面／对象视图】。
 * 三处消费者共用它：① 输入框可切右栏（`composerDockAllowed`）② 右栏新卡序 ③ 看板卡。
 */
export function objectViewOf(surface: ComposerSurface): boolean {
  // **按面判定**（唯一一处）：员工界面／对象视图 ⇒ true；普通会话 ⇒ false。
  return surface === "employee" || surface === "object";
}

/** 只有对象视图才允许"输入框可切右栏"（委派 `objectViewOf`，不另立第二套判定）。 */
export function composerDockAllowed(surface: ComposerSurface): boolean {
  return objectViewOf(surface);
}

/** 另一处（切换用）。 */
export function otherComposerDock(dock: ComposerDock): ComposerDock {
  return dock === "rail" ? "full" : "rail";
}

/**
 * **两处挂载互斥**的可核形式：给定当前的家，返回两处各挂几个。
 * 恒为 `{rail:1,full:0}` 或 `{rail:0,full:1}`。
 */
export function composerDockCounts(dock: ComposerDock): { rail: number; full: number } {
  return dock === "rail" ? { rail: 1, full: 0 } : { rail: 0, full: 1 };
}

/**
 * 输入框**实际落在哪里**：`rail` 只有在右栏真的活着时才算数；否则落回 `full`
 * （**不许出现"输入框没地方挂"**：右栏不活时它必须是底部通栏）。
 */
export function composerDockSlot(dock: ComposerDock, railActive: boolean, surface: ComposerSurface = "ordinary"): ComposerDock {
  // 普通会话：**恒内容区底部**（不看 dock、不看右栏在不在）；对象视图：选了 rail 且右栏活着才落右栏。
  if (!composerDockAllowed(surface)) return "full";
  return dock === "rail" && railActive ? "rail" : "full";
}
