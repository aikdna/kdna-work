import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
vi.mock("../api", () => ({wallOpenBrowser: vi.fn()}));
import { wallOpenBrowser } from "../api";
import { AccountBrowserLink } from "./AccountBrowserLink";
import { initI18n } from "../i18n";
initI18n();
afterEach(() => { cleanup(); delete (globalThis as any).__TAURI__; vi.clearAllMocks(); });
it("opens a native account page through the allowlisted sidecar handoff", async () => {
  (globalThis as any).__TAURI__ = {};
  vi.mocked(wallOpenBrowser).mockResolvedValue({ok:true,browser_opened:true});
  render(<AccountBrowserLink href="https://account.aikdna.cn/me?lang=zh" destination="profile" region="domestic" lang="zh">账号资料</AccountBrowserLink>);
  fireEvent.click(screen.getByRole("link"));
  await waitFor(() => expect(wallOpenBrowser).toHaveBeenCalledWith("profile", "domestic", "zh", undefined));
  expect(screen.queryByRole("alert")).toBeNull();
});
it("reports an unavailable native browser without pretending it opened", async () => {
  (globalThis as any).__TAURI__ = {};
  vi.mocked(wallOpenBrowser).mockResolvedValue({ok:true,browser_opened:false});
  render(<AccountBrowserLink href="https://account.aikdna.com/terms" destination="terms" region="overseas" lang="en">Terms</AccountBrowserLink>);
  fireEvent.click(screen.getByRole("link"));
  expect((await screen.findByRole("alert")).textContent).toContain("未能打开浏览器");
});
