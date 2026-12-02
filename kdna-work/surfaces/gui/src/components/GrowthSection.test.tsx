// Settings ▸ 通用 — the growth block (Track G · G4, 2026-09-26). The assertions pin what the block
// exists to make visible, and nothing more:
//   · whether background reflection is on or off, and the configured cadence/model when present;
//   · the gates that stop it (running / parked / usage ceiling) and how many sessions were skipped;
//   · how full the two bounded memory files are, and how many parked ideas are waiting (inert).
// RED before this change (the shape before this unit): no such component exists, so this file fails
// to import; hardcoding "已开" instead of reading `reflection.enabled` fails the first case.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api", () => ({ getGrowthStatus: vi.fn(), setGrowthEnabled: vi.fn() }));

import { getGrowthStatus, setGrowthEnabled } from "../api";
import { GrowthSection } from "./GrowthSection";
import { initI18n } from "../i18n";

initI18n(); // zh default — the product's primary voice

afterEach(() => {
  cleanup();
  vi.clearAllMocks(); // 每个用例从零数调用次数（写失败那条要靠"这一次"计数）
});

const STATUS = {
  bounded_memory: {
    root: "/state/memory",
    files: [
      {
        kind: "user_profile",
        title: "用户画像",
        path: "/state/memory/user_profile.md",
        entries: 3,
        chars: 40,
        char_limit: 1375,
        full: false,
      },
    ],
  },
  reflection: { enabled: false, configured: false, available: false },
  skill_curator: {},
  proposals: [{ name: "idea-1" }, { name: "idea-2" }],
  reflection_gates: {
    skip_running_sessions: true,
    skip_parked_sessions: true,
    budget_blocked: true,
    last_skips: { s1: "session_running" },
  },
};

describe("GrowthSection", () => {
  it("reports the switch state and the gates as the endpoint reports them", async () => {
    (getGrowthStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue(
      STATUS,
    );

    render(<GrowthSection />);

    await waitFor(() => expect(screen.getByText(/已关（默认）/)).toBeTruthy());
    expect(screen.getByText(/已到用量上限/)).toBeTruthy();
    expect(screen.getByText("本进程内跳过 1 个会话")).toBeTruthy();
    expect(screen.getByText(/用户画像 3\/1375/)).toBeTruthy();
    expect(screen.getByText(/停放的提案 2 条/)).toBeTruthy();
    expect(screen.queryByText(/state\/memory/)).toBeNull(); // never the store's own path
  });

  it("gives a way back when the first read fails, and takes it", async () => {
    const read = getGrowthStatus as unknown as {
      mockRejectedValue: (v: unknown) => void;
      mockResolvedValue: (v: unknown) => void;
    };
    read.mockRejectedValue(new Error("no answer"));

    render(<GrowthSection />);

    // 读失败：一句"读不到" ＋ 一条再读一次的路（不是"只能切页重进"）
    expect(await screen.findByText(/读不到成长状态/)).toBeTruthy();
    const retry = screen.getByRole("button", { name: "重试" });

    read.mockResolvedValue(STATUS);
    fireEvent.click(retry);

    // 点一次就回到那几行事实
    await waitFor(() => expect(screen.getByText(/已关（默认）/)).toBeTruthy());
    expect(screen.queryByText(/读不到成长状态/)).toBeNull();
  });

  it("reads the cadence where the endpoint actually puts it (reflection.config)", async () => {
    // 这份 mock 是**真载荷**的形状（2026-09-26 跑 `manager.growth_status()` 观测）：
    // `reflection` 顶层有 `model`，但没有 `every_n_turns`；节拍在 `reflection.config` 下。
    // RED before this fix: 组件读的是顶层 `every_n_turns`，所以节拍**从来不显示**，这条必红。
    (getGrowthStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue({
      ...STATUS,
      reflection: {
        enabled: true,
        configured: true,
        available: true,
        model: "light-model",
        own_model: true,
        config: {
          enabled: true,
          model: "light-model",
          every_n_turns: 7,
          timeout_seconds: 20.0,
          min_turn_chars: 200,
          max_digest_chars: 4000,
        },
      },
    });

    render(<GrowthSection />);

    await waitFor(() => expect(screen.getByText(/已开/)).toBeTruthy());
    expect(screen.getByText(/每 N 轮 7/)).toBeTruthy();
  });

  it("says it is writing while the write is in flight", async () => {
    const read = getGrowthStatus as unknown as { mockResolvedValue: (v: unknown) => void };
    const write = setGrowthEnabled as unknown as {
      mockReturnValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    read.mockResolvedValue({ ...STATUS, reflection: { enabled: false, configured: false } });
    let release: (v: unknown) => void = () => {};
    write.mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );

    render(<GrowthSection />);

    const toggle = await screen.findByRole("switch");
    fireEvent.click(toggle);

    try {
      // 在飞：开关禁用 **且** 说清正在写，而不是只把开关变灰（慢盘上像卡住）
      await waitFor(() => expect(screen.getByText("正在写入…")).toBeTruthy());
      expect((screen.getByRole("switch") as HTMLButtonElement).disabled).toBe(true);

      release({ ok: true, enabled: true });
      await waitFor(() => expect(screen.queryByText("正在写入…")).toBeNull());
      expect((screen.getByRole("switch") as HTMLButtonElement).disabled).toBe(false);
      expect(write.mock.calls.length).toBe(1);
    } finally {
      // 本用例点过一次开关：**无论断言成败**都把写计数清掉，后面的旧用例才按"这一次"数得上
      // （B 那笔的 afterEach 也会清一次；这里写清楚，让 D 单独落地、单独负控时都不污染别人）
      vi.mocked(setGrowthEnabled).mockClear();
    }
  });

  it("shows the switch in the state the endpoint reports", async () => {
    (getGrowthStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue({
      ...STATUS,
      reflection: { enabled: true, configured: true, available: true },
    });

    render(<GrowthSection />);

    const toggle = await screen.findByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("true");
  });

  it("writes the switch through the route, then re-reads", async () => {
    const read = getGrowthStatus as unknown as { mockResolvedValue: (v: unknown) => void };
    const write = setGrowthEnabled as unknown as {
      mockResolvedValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    read.mockResolvedValue({ ...STATUS, reflection: { enabled: true, configured: true } });
    write.mockResolvedValue({ ok: true, enabled: false });

    render(<GrowthSection />);

    const toggle = await screen.findByRole("switch");
    fireEvent.click(toggle);

    await waitFor(() => expect(write.mock.calls.length).toBe(1));
    expect(write.mock.calls[0][0]).toBe(false);
    await waitFor(() =>
      expect(
        (getGrowthStatus as unknown as { mock: { calls: unknown[][] } }).mock.calls.length,
      ).toBeGreaterThanOrEqual(2),
    );
  });

  it("keeps the facts on screen when the write fails, and says so in place", async () => {
    const read = getGrowthStatus as unknown as { mockResolvedValue: (v: unknown) => void };
    const write = setGrowthEnabled as unknown as {
      mockRejectedValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    read.mockResolvedValue({ ...STATUS, reflection: { enabled: false, configured: false } });
    write.mockRejectedValue(new Error("no answer"));

    render(<GrowthSection />);

    const toggle = await screen.findByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("false");

    fireEvent.click(toggle);

    // 行内说清"没改成功"……
    await waitFor(() => expect(screen.getByText(/没有改成功/)).toBeTruthy());
    // ……而**事实行还在**（不是整块塌成"读不到"）
    await waitFor(() => expect(screen.getByText(/已关（默认）/)).toBeTruthy());
    expect(screen.queryByText(/读不到成长状态/)).toBeNull();
    // 开关仍在原位、仍可用 —— 再点一次就是重试
    const after = screen.getByRole("switch");
    expect((after as HTMLButtonElement).disabled).toBe(false);
    expect(write.mock.calls.length).toBe(1);
  });
});
