// Settings ▸ Appearance ▸ 检查更新 — the honesty contract (step 16, D30).
//
// WHY THIS FILE IS WRITTEN AGAINST `SettingsView` AND NOT ONLY AGAINST 更新中心: the lie that
// step 16 fixed lived HERE. `checkForUpdate()` collapsed "the feed answered, nothing newer" and
// "the invoke threw" into one `null`, and the card printed 已是最新版本 for both. Our own release
// channel has no published build yet, so a real desktop check today throws a 404 — meaning the old
// card told a user who had never received an update that they were up to date.
//
// This test is deliberately tree-agnostic: it renders the component and clicks the real button by
// its label, so the SAME FILE run against the parent commit is the red control (see the step-16
// evidence §红→绿). It asserts the negative first — "must not say 已是最新" — because that is the
// defect; the positive (an honest failure line) follows.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { SettingsView } from "./SettingsView";
import { initI18n } from "../i18n";

initI18n();

// The desktop shell, reduced to what this test needs: an `invoke` that FAILS the update check the
// way an unreachable feed fails, and no-ops for everything else (autostart / keep-awake reads).
function installFailingTauri() {
  (globalThis as any).__TAURI__ = {
    core: {
      invoke: (cmd: string) => {
        if (cmd === "check_for_update") {
          return Promise.reject(new Error("update check failed: 404 Not Found"));
        }
        return Promise.resolve(null);
      },
    },
  };
}

afterEach(() => {
  cleanup();
  delete (globalThis as any).__TAURI__;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Settings ▸ 检查更新 (D30)", () => {
  it("shows the installed preview and a regular update when moving from 0.x to 1.0", async () => {
    vi.stubGlobal("__TAURI__", { core: {
      invoke: async (command: string) => {
        if (command === "current_update_channel") return { version: "0.1.4", channel: "stable" };
        if (command === "check_for_update") return { version: "1.0.0", channel: "stable" };
        return null;
      },
    } });
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) }) as Response));
    render(<SettingsView />);
    const updates = within(await screen.findByTestId("settings-update-controls"));
    expect(await updates.findByText("当前预览版 0.1.4")).toBeTruthy();
    expect(updates.queryByText("通道：stable")).toBeNull();
    fireEvent.click(updates.getByRole("button", { name: "检查更新" }));
    expect(await updates.findByText("发现新版本 1.0.0")).toBeTruthy();
    expect(updates.getByRole("button", { name: "下载并安装" })).toBeTruthy();
  });

  it("shows the install failure and keeps the update available to retry", async () => {
    const install = vi.fn().mockRejectedValueOnce(new Error("connection closed")).mockResolvedValueOnce("up_to_date");
    (globalThis as any).__TAURI__ = {
      core: {
        Channel: class {},
        invoke: async (command: string) => {
          if (command === "check_for_update") return { version: "0.1.3", channel: "test" };
          if (command === "apply_update") return install();
          return null;
        },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) }) as Response));
    render(<SettingsView />);
    const updates = within(await screen.findByTestId("settings-update-controls"));
    fireEvent.click(await updates.findByRole("button", { name: "检查更新" }));
    expect(await updates.findByText("可更新至预览版 0.1.3")).toBeTruthy();
    fireEvent.click(await updates.findByRole("button", { name: "下载并安装" }));
    expect(await updates.findByText("更新失败。")).toBeTruthy();
    fireEvent.click(updates.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(install).toHaveBeenCalledTimes(2));
    expect(await updates.findByText("已是最新版本")).toBeTruthy();
    expect(updates.queryByText("更新失败。")).toBeNull();
    expect(updates.queryByRole("button", { name: "下载并安装" })).toBeNull();
  });

  it("identifies an independent test channel even when its source is unavailable", async () => {
    (globalThis as any).__TAURI__ = {
      core: {
        invoke: async (command: string) => {
          if (command === "current_update_channel") return { version: "0.1.4", channel: "rehearsal", feed_url: null };
          if (command === "check_for_update") throw "update_channel_unavailable";
          return null;
        },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) }) as Response));
    render(<SettingsView />);

    expect(await screen.findByText("通道：rehearsal")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "检查更新" }));
    expect((await screen.findByTestId("settings-update-unavailable")).textContent).toContain(
      "此版本没有可用的更新源。",
    );
    expect(screen.queryByTestId("settings-update-failed")).toBeNull();
    expect(screen.queryByText("已是最新版本")).toBeNull();
  });

  it("a FAILED check is never reported as 已是最新版本", async () => {
    installFailingTauri();
    // The rest of the page fetches freely; only what it gets back is irrelevant here.
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: true, json: async () => ({}) }) as Response),
    );
    render(<SettingsView />);

    const check = await screen.findByRole("button", { name: "检查更新" });
    fireEvent.click(check);

    // Wait until the card has actually SETTLED on a verdict, then say which verdict it must be.
    // (Asserting "not 已是最新" straight after the click would pass trivially — the card is still
    // on its idle state for a tick, which is exactly how a dishonest verdict hides in a test.)
    await waitFor(
      () => {
        const settled =
          screen.queryByTestId("settings-update-failed") || screen.queryByText("已是最新版本");
        expect(settled).not.toBeNull();
      },
      { timeout: 3000 },
    );
    await waitFor(() => expect(screen.queryByText("已是最新版本")).toBeNull());
    expect(await screen.findByTestId("settings-update-failed")).toBeTruthy();
  });
});
