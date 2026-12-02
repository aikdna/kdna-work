import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SessionIntro } from "./SessionIntro";
import { TaskStarters } from "./TaskStarters";
import i18n, { initI18n } from "../i18n";

initI18n();

afterEach(async () => {
  cleanup();
  vi.clearAllMocks();
  await i18n.changeLanguage("zh");
});

describe("ordinary task welcome", () => {
  it("keeps only a decorative illustration and one heading above the composer", () => {
    render(<SessionIntro />);
    const intro = screen.getByTestId("session-intro");
    const illustration = intro.querySelector(".intro-task-illustration")!;
    const title = screen.getByRole("heading", { level: 1, name: "今天要做点什么？" });
    expect(illustration.getAttribute("aria-hidden")).toBe("true");
    expect(illustration.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getAllByRole("heading")).toHaveLength(1);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByTestId("intro-chips")).toBeNull();
    expect(screen.queryByTestId("intro-task-judgment-working")).toBeNull();
    expect(screen.queryByTestId("first-screen-segments")).toBeNull();
    expect(intro.querySelector(".greeting-mark")).toBeNull();
    expect(intro.querySelector(".intro-lede")).toBeNull();
  });

  it.each([
    {
      language: "zh",
      starters: [
        ["folder", "整理资料", "请帮我整理这些资料，提取重点，并按清晰的结构汇总。"],
        ["draft", "起草文稿", "请帮我起草一篇文稿。先和我确认主题、读者和用途，再整理结构与初稿。"],
        ["plan", "制定计划", "请帮我制定一份可执行的计划。先明确目标、时间安排和现有条件，再拆分步骤。"],
      ],
    },
    {
      language: "en",
      starters: [
        ["folder", "Organize materials", "Help me organize these materials, extract the key points, and summarize them clearly."],
        ["draft", "Draft a document", "Help me draft a document. First clarify the topic, audience, and purpose with me, then prepare an outline and a first draft."],
        ["plan", "Make a plan", "Help me make an actionable plan. First clarify the goal, timing, and available resources, then break it into steps."],
      ],
    },
  ])("offers three generic draft-only starters in $language", async ({ language, starters }) => {
    await i18n.changeLanguage(language);
    const onPrefill = vi.fn();
    render(<TaskStarters onPrefill={onPrefill} />);
    const chips = screen.getByTestId("intro-chips");
    expect(chips.querySelectorAll("button.intro-chip")).toHaveLength(3);
    expect(screen.queryByTestId("intro-task-judgment-working")).toBeNull();
    expect(screen.queryByTestId("intro-task-kdna")).toBeNull();
    expect(screen.queryByTestId("intro-task-hubspot")).toBeNull();
    expect(screen.queryByText(/KDNA|HubSpot|判断|judgment/i)).toBeNull();
    expect(chips.querySelector(".task-card")).toBeNull();
    expect(onPrefill).not.toHaveBeenCalled();
    for (const [id, label, prompt] of starters) {
      const starter = screen.getByTestId(`intro-task-${id}`);
      expect(starter.textContent?.trim()).toBe(label);
      expect(starter.getAttribute("type")).toBe("button");
      starter.click();
      expect(onPrefill).toHaveBeenCalledTimes(1);
      expect(onPrefill).toHaveBeenCalledWith(prompt);
      onPrefill.mockClear();
    }
  });
});
