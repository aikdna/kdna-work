import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { initI18n } from "../i18n";
import { UpdateBanner } from "./UpdateBanner";
import { UpdateCenter } from "./UpdateCenter";
import { setAvailableUpdate } from "../updates";

initI18n();

const update = {
  version: "0.2.3",
  channel: "stable",
  body: "Prepared release notes",
  feed_url: "https://updates.example.test/work/latest.json",
};

type Progress =
  | { phase: "downloading"; downloaded_bytes: number; total_bytes: number | null }
  | { phase: "verifying" | "installing" | "restarting" };

class TestChannel {
  onmessage?: (progress: Progress) => void;
}

function installBridge() {
  const handlers = new Map<string, (event: { payload: unknown }) => void>();
  const attempts: Array<{
    progress: TestChannel;
    finish: (outcome: "restarting" | "up_to_date") => void;
    fail: (error: Error) => void;
  }> = [];
  vi.stubGlobal("__TAURI__", {
    core: {
      Channel: TestChannel,
      invoke: vi.fn((command: string, args?: { progress: TestChannel }) => {
        if (command === "check_for_update") return Promise.resolve(update);
        if (command === "current_update_channel") return Promise.resolve({ ...update, version: "0.2.2" });
        if (command !== "apply_update" || !args?.progress.onmessage) return Promise.reject(new Error(command));
        return new Promise((finish, fail) => attempts.push({ progress: args.progress, finish, fail }));
      }),
    },
    event: {
      listen: async (name: string, handler: (event: { payload: unknown }) => void) => {
        handlers.set(name, handler);
        return () => handlers.delete(name);
      },
    },
  });
  return {
    announce: (info = update) => act(() => handlers.get("updater:update-available")?.({ payload: info })),
    attempts,
  };
}

afterEach(() => {
  cleanup();
  setAvailableUpdate(null);
  vi.unstubAllGlobals();
});

it("shows only the new version and one action, then reports actual progress through completion and retry", async () => {
  const bridge = installBridge();
  render(<><UpdateBanner /><UpdateCenter /></>);
  bridge.announce({ ...update, version: "1.0.0" });
  const banner = within(await screen.findByTestId("update-banner"));
  expect(banner.getByText("发现新版本 1.0.0")).toBeTruthy();
  bridge.announce();
  expect(banner.getByText("可更新至预览版 0.2.3")).toBeTruthy();
  expect(banner.queryByText("通道：stable")).toBeNull();
  expect(banner.queryByText(update.body)).toBeNull();

  fireEvent.click(screen.getByTestId("update-check"));
  expect(await screen.findByTestId("update-install")).toBeTruthy();
  fireEvent.click(banner.getByTestId("update-download"));
  expect(bridge.attempts).toHaveLength(1);
  expect(banner.getByText("正在准备更新…")).toBeTruthy();
  expect(banner.queryByTestId("update-download")).toBeNull();
  expect(screen.queryByTestId("update-install")).toBeNull();

  const [first] = bridge.attempts;
  act(() => first.progress.onmessage?.({ phase: "downloading", downloaded_bytes: 0, total_bytes: null }));
  expect(banner.getByRole("progressbar").hasAttribute("value")).toBe(false);
  expect(banner.getByText("正在下载…")).toBeTruthy();
  act(() => first.progress.onmessage?.({ phase: "downloading", downloaded_bytes: 12_000, total_bytes: null }));
  expect(banner.getByText(/已接收 12,000 字节/)).toBeTruthy();
  expect(banner.queryByText(/0%/)).toBeNull();

  act(() => first.progress.onmessage?.({ phase: "verifying" }));
  bridge.announce();
  expect(banner.getByText("正在验证更新签名…")).toBeTruthy();
  expect(banner.queryByRole("progressbar")).toBeNull();
  await act(async () => first.fail(new Error("signature check failed")));
  expect(banner.getByText("更新失败。")).toBeTruthy();
  fireEvent.click(banner.getByRole("button", { name: "重试" }));
  expect(bridge.attempts).toHaveLength(2);
  act(() => first.progress.onmessage?.({ phase: "downloading", downloaded_bytes: 1, total_bytes: 1 }));
  expect(banner.getByText("正在准备更新…")).toBeTruthy();

  const second = bridge.attempts[1];
  act(() => second.progress.onmessage?.({ phase: "downloading", downloaded_bytes: 12_000, total_bytes: 3_000_000 }));
  expect(banner.getByRole("progressbar").getAttribute("value")).toBe("0.4");
  expect(banner.getByText(/不到 1%/)).toBeTruthy();
  act(() => second.progress.onmessage?.({ phase: "downloading", downloaded_bytes: 1_500_000, total_bytes: 3_000_000 }));
  expect(banner.getByRole("progressbar").getAttribute("value")).toBe("50");
  expect(banner.getByText(/50%/)).toBeTruthy();
  act(() => second.progress.onmessage?.({ phase: "verifying" }));
  act(() => second.progress.onmessage?.({ phase: "installing" }));
  expect(banner.getByText("正在安装…")).toBeTruthy();
  expect(banner.queryByTestId("update-download")).toBeNull();
  expect(banner.queryByTestId("update-dismiss")).toBeNull();
  act(() => second.progress.onmessage?.({ phase: "restarting" }));
  await act(async () => second.finish("restarting"));
  expect(banner.getByText("已安装，正在重启…")).toBeTruthy();
  expect(screen.queryByTestId("update-install")).toBeNull();
});
