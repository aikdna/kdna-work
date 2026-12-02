// Settings ▸ 通用 — the isolation block (Track G · G3, 2026-09-26). The assertions pin the two
// facts this surface exists for:
//   · a fallback must SAY, in words, that this session has no sandbox;
//   · a refusal must render the backend's own reason + config key VERBATIM (no re-wording);
// and the scope line must carry the backend's `covered_scope` unchanged.
// Plus the switch: `[executor].interactive_fallback` must be BOTH readable (the toggle shows what
// the backend reports) and writable (clicking it performs the same write the CLI performs, then
// re-reads). RED before this change (the shape before this unit): there is no such component, so
// this file fails to import; with the fallback sentence removed the first case fails on the missing
// sentence; with the switch removed (or made local-only) the write case fails — the CLI could still
// write that key, only the interface could not, which is the "能力在、路径缺失" shape itself.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api", () => ({ getIsolationStatus: vi.fn(), setExecutorFallback: vi.fn() }));

import { getIsolationStatus, setExecutorFallback } from "../api";
import { initI18n } from "../i18n";
import { IsolationStatusSection } from "./IsolationStatusSection";

initI18n(); // zh default — the product's primary voice

afterEach(() => {
  cleanup();
  vi.clearAllMocks(); // 每个用例从零数调用次数（写失败那条要靠"这一次"计数）
});

const FALLBACK = {
  platform: "darwin",
  preferred: "container",
  interactive_local_fallback_allowed: true,
  unattended_local_fallback_allowed: false,
  runtime: { available: false, name: "docker", version: "", detail: "not installed" },
  decision: { backend: "local", fell_back: true },
  refused: null,
  sandbox_tools: { platform: "darwin", covered_scope: "/Users/someone/project", limits: {} },
};

describe("IsolationStatusSection", () => {
  it("says out loud that this session has no sandbox when the decision fell back", async () => {
    (getIsolationStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue(
      FALLBACK,
    );

    render(<IsolationStatusSection />);

    await waitFor(() =>
      expect(
        screen.getByText("这条会话没有沙箱：容器运行时不可用，命令在本机未隔离执行。"),
      ).toBeTruthy(),
    );
    expect(screen.getByText(/\/Users\/someone\/project/)).toBeTruthy();
  });

  it("gives a way back when the first read fails, and takes it", async () => {
    const read = getIsolationStatus as unknown as {
      mockRejectedValue: (v: unknown) => void;
      mockResolvedValue: (v: unknown) => void;
    };
    read.mockRejectedValue(new Error("no answer"));

    render(<IsolationStatusSection />);

    // 读失败：一句"读不到" ＋ 一条再读一次的路（不是"只能切页重进"）
    expect(await screen.findByText(/读不到隔离状态/)).toBeTruthy();
    const retry = screen.getByRole("button", { name: "重试" });

    read.mockResolvedValue(FALLBACK);
    fireEvent.click(retry);

    // 点一次就回到那三行事实
    await waitFor(() =>
      expect(
        screen.getByText("这条会话没有沙箱：容器运行时不可用，命令在本机未隔离执行。"),
      ).toBeTruthy(),
    );
    expect(screen.queryByText(/读不到隔离状态/)).toBeNull();
  });

  it("renders the refusal's own reason and config key verbatim", async () => {
    (getIsolationStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue({
      ...FALLBACK,
      decision: null,
      refused: {
        reason: "isolated execution backend unavailable: docker (not installed)",
        config_key: "interactive_fallback",
      },
    });

    render(<IsolationStatusSection />);

    await waitFor(() =>
      expect(
        screen.getByText(/isolated execution backend unavailable: docker \(not installed\)/),
      ).toBeTruthy(),
    );
    expect(screen.getAllByText(/interactive_fallback/).length).toBeGreaterThanOrEqual(1);
  });

  it("shows the refusal switch in the state the backend reports", async () => {
    (getIsolationStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue({
      ...FALLBACK,
      interactive_local_fallback_allowed: false, // the backend says "refuse"
    });

    render(<IsolationStatusSection />);

    const toggle = await screen.findByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("true");
  });

  it("says it is writing while the write is in flight", async () => {
    const read = getIsolationStatus as unknown as {
      mockResolvedValue: (v: unknown) => void;
    };
    const write = setExecutorFallback as unknown as {
      mockReturnValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    read.mockResolvedValue({ ...FALLBACK, interactive_local_fallback_allowed: true });
    let release: (v: unknown) => void = () => {};
    write.mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );

    render(<IsolationStatusSection />);

    const toggle = await screen.findByRole("switch");
    fireEvent.click(toggle);

    try {
      // 在飞：开关禁用 **且** 说清正在写，而不是只把开关变灰（慢盘上像卡住）
      await waitFor(() => expect(screen.getByText("正在写入…")).toBeTruthy());
      expect((screen.getByRole("switch") as HTMLButtonElement).disabled).toBe(true);

      release({ ok: true, interactive_fallback: "refuse" });
      await waitFor(() => expect(screen.queryByText("正在写入…")).toBeNull());
      expect((screen.getByRole("switch") as HTMLButtonElement).disabled).toBe(false);
      expect(write.mock.calls.length).toBe(1);
    } finally {
      // 本用例点过一次开关：**无论断言成败**都把写计数清掉，后面的旧用例才按"这一次"数得上
      // （A 那笔的 afterEach 也会清一次；这里写清楚，让 D 单独落地、单独负控时都不污染别人）
      vi.mocked(setExecutorFallback).mockClear();
    }
  });

  it("writes the same key the CLI writes, then re-reads", async () => {
    const read = getIsolationStatus as unknown as {
      mockResolvedValue: (v: unknown) => void;
    };
    const write = setExecutorFallback as unknown as {
      mockResolvedValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    read.mockResolvedValue({ ...FALLBACK, interactive_local_fallback_allowed: true });
    write.mockResolvedValue({ ok: true, interactive_fallback: "refuse" });

    render(<IsolationStatusSection />);

    const toggle = await screen.findByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("false");

    fireEvent.click(toggle);

    await waitFor(() => expect(write.mock.calls.length).toBe(1));
    expect(write.mock.calls[0][0]).toBe(false); // refuse ON ⇒ the route is asked for allow:false
    await waitFor(() =>
      expect(
        (getIsolationStatus as unknown as { mock: { calls: unknown[][] } }).mock.calls.length,
      ).toBeGreaterThanOrEqual(2),
    ); // …and the screen is re-read rather than trusting a local flip
  });

  it("keeps the three facts on screen when the write fails, and says so in place", async () => {
    const read = getIsolationStatus as unknown as {
      mockResolvedValue: (v: unknown) => void;
    };
    const write = setExecutorFallback as unknown as {
      mockRejectedValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    read.mockResolvedValue({ ...FALLBACK, interactive_local_fallback_allowed: true });
    write.mockRejectedValue(new Error("no answer"));

    render(<IsolationStatusSection />);

    const toggle = await screen.findByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("false");

    fireEvent.click(toggle);

    // 行内说清"没改成功"……
    await waitFor(() => expect(screen.getByText(/没有改成功/)).toBeTruthy());
    // ……而**事实行还在**（不是整块塌成"读不到"）
    expect(
      screen.getByText("这条会话没有沙箱：容器运行时不可用，命令在本机未隔离执行。"),
    ).toBeTruthy();
    expect(screen.queryByText(/读不到隔离状态/)).toBeNull();
    // 开关仍在原位、仍可用 —— 再点一次就是重试
    const after = screen.getByRole("switch");
    expect((after as HTMLButtonElement).disabled).toBe(false);
    expect(write.mock.calls.length).toBe(1);
  });
});
