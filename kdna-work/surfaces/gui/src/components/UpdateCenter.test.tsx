// 更新中心 (step 16, D30) — the four outcomes, and the one that must never be faked.
//
// The page exists because the old Settings card read a FAILED check as "已是最新版本": the bridge
// collapsed "the feed answered, nothing newer" and "the invoke threw" into a single `null`. These
// tests pin the contract that replaced it: an error is an error, an answered-nothing is `latest`,
// and a window with no updater says so.
//
// The update outcome is injected through `__KDNAWORK_UPDATER__` — the documented runtime seam in
// `src/updates.ts` (the same convention as `__COWORKER_HTTP__` / `__OCW_PLATFORM__`). No test here
// pretends to be the whole Tauri shell; only the updater bridge is replaced, and whatever it
// returns is what the UI is expected to say.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { UpdateCenter } from "./UpdateCenter";
import i18n, { initI18n } from "../i18n";
import type { UpdateInfo } from "../updates";

initI18n();

const CHANNEL: UpdateInfo = {
  version: "0.1.2",
  date: null,
  body: null,
  channel: "stable",
  feed_url: "https://updates.example.test/work/latest.json",
};

function injectUpdater(check: () => Promise<UpdateInfo | null>, version = CHANNEL.version) {
  (globalThis as any).__KDNAWORK_UPDATER__ = {
    check,
    channel: async () => ({ ...CHANNEL, version }),
  };
}

async function clickCheck() {
  fireEvent.click(await screen.findByTestId("update-check"));
}

afterEach(async () => {
  cleanup();
  delete (globalThis as any).__KDNAWORK_UPDATER__;
  delete (globalThis as any).__TAURI__;
  vi.restoreAllMocks();
  await i18n.changeLanguage("zh");
});

describe("Update center — the verdict is never faked", () => {
  it("a FAILED check reports a failure and the real reason — it must not read as 已是最新", async () => {
    injectUpdater(async () => {
      throw new Error("update check failed: 404 Not Found");
    });
    render(<UpdateCenter />);
    // The channel card names the source before any check runs (that part is a build fact).
    expect(await screen.findByTestId("update-feed-url")).toBeTruthy();

    await clickCheck();
    const failed = await screen.findByTestId("update-error");
    expect(failed.textContent).toContain("暂时取不到更新信息");
    expect(failed.textContent).toContain("404");
    await waitFor(() => expect(screen.queryByTestId("update-latest")).toBeNull());
    expect(screen.queryByText("已是最新版本")).toBeNull();
  });

  it("an answered feed with nothing newer is the ONLY thing that may say 已是最新", async () => {
    injectUpdater(async () => null);
    render(<UpdateCenter />);
    await clickCheck();
    expect((await screen.findByTestId("update-latest")).textContent).toContain("已是最新版本");
    expect(screen.queryByTestId("update-error")).toBeNull();
  });

  it.each([
    { language: "zh", current: "0.1.2", newer: "0.2.0",
      currentLabel: "当前预览版 0.1.2", availableLabel: "可更新至预览版 0.2.0" },
    { language: "en", current: "0.9.7", newer: "0.9.8",
      currentLabel: "Preview 0.9.7", availableLabel: "Preview 0.9.8 is available" },
    { language: "en", current: "1.0.0", newer: "1.1.0",
      currentLabel: "Version 1.0.0", availableLabel: "Version 1.1.0 is available" },
  ])("shows $current and $newer version labels in $language with one install path", async ({
    language, current, newer, currentLabel, availableLabel,
  }) => {
    await i18n.changeLanguage(language);
    injectUpdater(async () => ({ ...CHANNEL, version: newer, body: "notes" }), current);
    render(<UpdateCenter />);
    expect(await screen.findByText(currentLabel)).toBeTruthy();
    expect(screen.getByTestId("update-channel-card").textContent).not.toContain("stable");
    await clickCheck();
    expect((await screen.findByTestId("update-available")).textContent).toBe(availableLabel);
    expect(await screen.findByTestId("update-install")).toBeTruthy();
    expect(screen.queryByTestId("update-latest")).toBeNull();
  });

  it("a desktop build without a source identifies its test channel and explains why it cannot check", async () => {
    const invoke = vi.fn(async (command: string) => {
      if (command === "current_update_channel") return { ...CHANNEL, channel: "rehearsal", feed_url: null };
      throw "update_channel_unavailable";
    });
    (globalThis as any).__TAURI__ = { core: { invoke } };
    render(<UpdateCenter />);

    expect(await screen.findByText("通道：rehearsal")).toBeTruthy();
    await clickCheck();
    expect((await screen.findByTestId("update-channel-unavailable")).textContent).toContain(
      "此版本没有可用的更新源。",
    );
    expect(invoke).toHaveBeenCalledWith("check_for_update");
    expect(screen.queryByTestId("update-feed-url")).toBeNull();
    expect(screen.queryByTestId("update-center-unsupported")).toBeNull();
    expect(screen.queryByTestId("update-error")).toBeNull();
    expect(screen.queryByTestId("update-latest")).toBeNull();
  });

  it("a window with no updater at all says so — and still refuses to claim 已是最新", async () => {
    // No seam and no __TAURI__: exactly what the browser dev shell is.
    render(<UpdateCenter />);
    expect(await screen.findByTestId("update-center-unsupported")).toBeTruthy();
    await clickCheck();
    expect((await screen.findByTestId("update-unsupported")).textContent).toContain("没有可检查的更新通道");
    expect(screen.queryByText("已是最新版本")).toBeNull();
  });
});
