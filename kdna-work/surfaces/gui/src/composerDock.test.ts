// 批次 3 收尾 ③ 单测：输入框两处挂载的**默认／互斥／不许消失**。
import { describe, expect, it } from "vitest";
import { DEFAULT_COMPOSER_DOCK, composerDockAllowed, composerDockCounts, composerDockSlot, otherComposerDock } from "./composerDock";

describe("③ 底部输入框两处挂载（定稿 §三）", () => {
  it("**默认＝内容区底部**（Owner 更正：右栏输入框只属员工界面；普通会话一律不动）", () => {
    expect(DEFAULT_COMPOSER_DOCK).toBe("full");
  });
  it("可切另一处：rail ⇄ full", () => {
    expect(otherComposerDock("rail")).toBe("full");
    expect(otherComposerDock("full")).toBe("rail");
  });
  it("**两处互斥**：任一时刻恰好一处挂着（0/1），不存在两处都挂或都不挂", () => {
    for (const d of ["rail", "full"] as const) {
      const c = composerDockCounts(d);
      expect(c.rail + c.full).toBe(1);
      expect([0, 1]).toContain(c.rail);
      expect([0, 1]).toContain(c.full);
    }
  });
  it("**门槛单一来源**：只有对象视图才允许可切右栏；**普通会话恒内容区底部**", () => {
    expect(composerDockAllowed("object")).toBe(true);
    expect(composerDockAllowed("employee")).toBe(true);   // 员工界面＝对象视图
    expect(composerDockAllowed("ordinary")).toBe(false);
    // 普通会话：不管 dock 选了什么、右栏在不在 ⇒ 恒 full（这就是"回基线"）
    expect(composerDockSlot("rail", true, "ordinary")).toBe("full");
    expect(composerDockSlot("rail", false, "ordinary")).toBe("full");
    expect(composerDockSlot("full", true, "ordinary")).toBe("full");
    // 对象视图（今天还不存在）：选了 rail 且右栏活着才落右栏；否则也是 full
    expect(composerDockSlot("rail", true, "object")).toBe("rail");
    expect(composerDockSlot("rail", true, "employee")).toBe("rail");   // 该面内可切右栏
    expect(composerDockSlot("rail", false, "object")).toBe("full");
  });
});
