// TurnProgress — the inline, collapsible progress line (owner decision 2026-09-16, D6 rev).
// Contract: every segment appears ONLY when it has data, and with nothing to say the line takes
// no space at all. The clock is measured from the app's own turn state — the protocol carries no
// duration, so nothing here may quote one.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { TurnProgress, formatDuration } from "./TurnProgress";
import i18n, { initI18n } from "../i18n";

initI18n();

beforeEach(async () => {
  await i18n.changeLanguage("zh");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("TurnProgress", () => {
  it("renders nothing when there is no plan, no turn and no subagent", () => {
    render(<TurnProgress todo={[]} running={false} subagents={0} />);
    expect(screen.queryByTestId("turn-progress")).toBeNull();
  });

  it("states the plan as done/total and opens into the real steps", () => {
    render(
      <TurnProgress
        todo={[
          { content: "读材料", status: "done" },
          { content: "写草稿", status: "in_progress" },
          { content: "校对", status: "pending" },
        ]}
        running={false}
        subagents={0}
      />,
    );
    const line = screen.getByTestId("turn-progress-toggle").textContent || "";
    // **F-05（Owner 2026-09-27）**：没做完（1/3）**不许带勾**——那个勾只在 `done === total` 时出现。
    expect(line).toContain("计划 1/3");
    expect(line).not.toContain("✓");
    expect(screen.queryByTestId("turn-progress-plan")).toBeNull();
    fireEvent.click(screen.getByTestId("turn-progress-toggle"));
    const plan = screen.getByTestId("turn-progress-plan");
    expect(plan.textContent).toContain("写草稿");
    expect(plan.textContent).toContain("校对");
    expect(screen.getByTestId("turn-progress-toggle").getAttribute("aria-expanded")).toBe("true");
  });

  // Step 5 (D15): the line is LIVE-only. A finished turn's duration belongs to the answer that
  // finished it (its identity row states `完成 8s`), so this line drops the segment the moment
  // there is no turn to time — it no longer leaves a number floating over an empty column.
  it("times a live turn from the app's own start instant, and never invents one", () => {
    vi.useFakeTimers();
    const view = render(<TurnProgress todo={[]} running subagents={0} startedAt={Date.now()} />);
    act(() => {
      vi.advanceTimersByTime(80_000);
    });
    expect(screen.getByTestId("turn-progress-toggle").textContent).toContain("用时 1m20s");
    view.rerender(<TurnProgress todo={[]} running={false} subagents={0} />);
    // The finished turn leaves this line entirely: no clock, no plan, no subagent → no line.
    expect(screen.queryByTestId("turn-progress")).toBeNull();
  });

  it("keeps a plan visible after the turn ends, without the clock", () => {
    render(
      <TurnProgress
        todo={[{ content: "写草稿", status: "done" }]}
        running={false}
        subagents={0}
      />,
    );
    const line = screen.getByTestId("turn-progress-toggle").textContent || "";
    expect(line).toContain("计划 1/1 ✓");
    expect(line).not.toContain("用时");
  });

  it("keeps plan and subagents but no invented clock when a running turn has no observed start", () => {
    vi.useFakeTimers();
    render(<TurnProgress todo={[{ content: "继续校对", status: "in_progress" }]}
      running subagents={2} connected />);
    const line = () => screen.getByTestId("turn-progress-toggle").textContent || "";
    expect(line()).toContain("计划 0/1");
    expect(line()).toContain("协作任务进行中");
    expect(line()).not.toContain("用时");
    const before = line();
    act(() => { vi.advanceTimersByTime(5_000); });
    expect(line()).toBe(before);
    fireEvent.click(screen.getByTestId("turn-progress-toggle"));
    expect(screen.getByTestId("turn-progress-plan").textContent).toContain("继续校对");
  });

  it("shows active delegation without mistaking parent tool calls for a child count", () => {
    const view = render(<TurnProgress todo={[]} running subagents={2} />);
    expect(screen.getByTestId("turn-progress-toggle").textContent).toContain("协作任务进行中");
    view.rerender(<TurnProgress todo={[]} running subagents={0} />);
    // No remaining plan, observed clock or subagent means there is no line to show.
    expect(screen.queryByTestId("turn-progress")).toBeNull();
  });

  it("formats durations the way the line reads them", () => {
    expect(formatDuration(0)).toBe("0s");
    expect(formatDuration(12_400)).toBe("12s");
    expect(formatDuration(80_000)).toBe("1m20s");
    expect(formatDuration(3_600_000)).toBe("60m00s");
  });
});

// **F-05（Owner 2026-09-27）**：`✓` **只在真的做完了**（`done === total`）时出现。
describe("F-05：那个勾只在做完时出现", () => {
  const render3 = (todo: { content: string; status: "pending" | "in_progress" | "done" }[]) =>
    render(<TurnProgress todo={todo as never} running={false} subagents={0} />);

  it("`done < total` ⇒ **没有勾**（「计划 0/3」，不是「0/3 ✓」）", () => {
    render3([{ content: "读材料", status: "pending" }, { content: "写草稿", status: "pending" },
             { content: "校对", status: "pending" }]);
    const line = screen.getByTestId("turn-progress-toggle").textContent || "";
    expect(line).toContain("计划 0/3");
    expect(line).not.toContain("✓");            // **负向**：没做完带勾必红
  });

  it("`done === total` ⇒ **带勾**", () => {
    render3([{ content: "读材料", status: "done" }, { content: "写草稿", status: "done" },
             { content: "校对", status: "done" }]);
    const line = screen.getByTestId("turn-progress-toggle").textContent || "";
    expect(line).toContain("计划 3/3");
    expect(line).toContain("✓");
  });
});

// **F-06（Owner 2026-09-27）**：**连接断了 ⇒ 计时不许继续涨**（`running` 可能仍是上一次的 true，
// 但断线之后这一轮不可能还在往前跑）。做法＝这段直接不显示（复用既有词条、零新文案）。
describe("F-06：断开之后时长不再涨", () => {
  it("连不上 ⇒ 只剩计划，**没有**时长那一段（跑再久也不长出来）", () => {
    vi.useFakeTimers();
    render(<TurnProgress todo={[{ content: "写第一章", status: "pending" }] as never}
                        running subagents={0} startedAt={Date.now()} connected={false} />);
    const line = () => screen.getByTestId("turn-progress-toggle").textContent || "";
    expect(line()).toContain("计划 0/1");
    expect(line()).not.toContain(i18n.t("progress.elapsed", { time: "0s" }).replace("0s", ""));
    // **负向**：断开后仍涨 ⇒ 必红——推 5 秒再读，这一行**一个字都没变**。
    const before = line();
    act(() => { vi.advanceTimersByTime(5000); });
    expect(line()).toBe(before);
    expect(line()).not.toMatch(/\d+m?\d*s/);
    vi.useRealTimers();
  });

  it("连着 ⇒ 时长照常出现并往前走", () => {
    vi.useFakeTimers();
    render(<TurnProgress todo={[{ content: "写第一章", status: "pending" }] as never}
                        running subagents={0} startedAt={Date.now()} connected />);
    const line = () => screen.getByTestId("turn-progress-toggle").textContent || "";
    act(() => { vi.advanceTimersByTime(3000); });
    expect(line()).toContain("3s");
    vi.useRealTimers();
  });

  it("exposes an inline hard-stop button while running and invokes onInterrupt", () => {
    const onInterrupt = vi.fn();
    render(
      <TurnProgress
        todo={[{ content: "生成最终稿", status: "in_progress" }] as never}
        running
        subagents={0}
        startedAt={Date.now()}
        connected={false}
        onInterrupt={onInterrupt}
      />,
    );
    const btn = screen.getByTestId("turn-progress-stop") as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    expect(onInterrupt).toHaveBeenCalledOnce();
  });
});
