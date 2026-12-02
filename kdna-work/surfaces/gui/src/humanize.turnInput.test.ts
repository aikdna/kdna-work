import { describe, expect, it } from "vitest";
import { RESUME_TURN_MARKER, stepGroupTitle, turnInputText } from "./humanize";

// WF-24 (Owner 2026-09-25): the resume marker must not reach the transcript as a bare English
// capsule. Only the marker is translated; every real user input is passed through untouched.
describe("turnInputText", () => {
  const t = (key: string, options?: { defaultValue?: string }) =>
    (key === "chat.resumedTurn" ? "已恢复连接，继续上次的工作" : (options?.defaultValue ?? key));
  it("translates the resume marker and nothing else", () => {
    expect(turnInputText(RESUME_TURN_MARKER, t)).toBe("已恢复连接，继续上次的工作");
    expect(turnInputText(RESUME_TURN_MARKER, t)).not.toContain("(resumed)");
    expect(turnInputText("接着把它做完。", t)).toBe("接着把它做完。");
    expect(turnInputText("", t)).toBe("");
    expect(turnInputText(undefined, t)).toBe("");
  });
});

// WF-24/R3: the collapsed turn header names the group's first step instead of only counting it.
describe("stepGroupTitle", () => {
  it("names the first step and falls back to the bare count", () => {
    expect(stepGroupTitle("3 步", "使用了 list_directories")).toBe("使用了 list_directories · 3 步");
    expect(stepGroupTitle("3 步", "")).toBe("3 步");
  });
});

