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
import { initI18n } from "../i18n";
import type { UpdateInfo } from "../updates";

initI18n();

const CHANNEL: UpdateInfo = {
  version: "0.1.2",
  date: null,
  body: null,
  channel: "stable",
  feed_url: "https://updates.example.test/work/latest.json",
};

function injectUpdater(check: () => Promise<UpdateInfo | null>) {
  (globalThis as any).__KDNAWORK_UPDATER__ = {
    check,
    channel: async () => CHANNEL,
  };
}

async function clickCheck() {
  fireEvent.click(await screen.findByTestId("update-check"));
}

afterEach(() => {
  cleanup();
  delete (globalThis as any).__KDNAWORK_UPDATER__;
  delete (globalThis as any).__TAURI__;
  vi.restoreAllMocks();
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

  it("a newer build shows its version and the one install path", async () => {
    injectUpdater(async () => ({ ...CHANNEL, version: "0.2.0", body: "notes" }));
    render(<UpdateCenter />);
    await clickCheck();
    expect((await screen.findByTestId("update-available")).textContent).toContain("0.2.0");
    expect(await screen.findByTestId("update-install")).toBeTruthy();
    expect(screen.queryByTestId("update-latest")).toBeNull();
  });

  it("a desktop build without a source shows its channel and explains why it cannot check", async () => {
    const invoke = vi.fn(async (command: string) => {
      if (command === "current_update_channel") return { ...CHANNEL, feed_url: null };
      throw "update_channel_unavailable";
    });
    (globalThis as any).__TAURI__ = { core: { invoke } };
    render(<UpdateCenter />);

    expect(await screen.findByText("通道：stable")).toBeTruthy();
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
