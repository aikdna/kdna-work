import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api", () => ({
  getLegacyArchiveStatus: vi.fn(),
  openLegacyArchive: vi.fn(),
  getLegacyArchiveConversation: vi.fn(),
  closeLegacyArchive: vi.fn(),
}));

import { closeLegacyArchive, getLegacyArchiveConversation, getLegacyArchiveStatus, openLegacyArchive } from "../api";
import { initI18n } from "../i18n";
import { LegacyArchiveSection } from "./LegacyArchiveSection";

initI18n();

const status = {
  state: "available" as const,
  active_path: "/fixture/current",
  legacy_path: "/fixture/previous",
  legacy_files: { path: "/fixture/work-files", available: true },
  local_assets: { path: "/fixture/kdna-library", available: false },
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getLegacyArchiveStatus).mockResolvedValue(status);
});
afterEach(cleanup);

describe("legacy archive in Recovery", () => {
  it("opens an explicit archive, shows its conversation, then returns to the current data", async () => {
    vi.mocked(openLegacyArchive).mockResolvedValue({ handle: "fixture-copy", sessions: [{ id: "shared-id", title: "旧资料问题" }] });
    vi.mocked(getLegacyArchiveConversation).mockResolvedValue({
      title: "旧资料问题", messages: [{ role: "user", text: "归档中的旧对话正文" }],
    });
    let finishClose!: (reply: { ok: boolean }) => void;
    const pending = new Promise<{ ok: boolean }>((resolve) => { finishClose = resolve; });
    vi.mocked(closeLegacyArchive).mockReturnValue(pending);

    render(<LegacyArchiveSection />);
    expect(await screen.findByText("/fixture/current")).toBeTruthy();
    expect(screen.getByText(/已找到目录.*fixture\/work-files/)).toBeTruthy();
    expect(screen.getByText(/未发现.*\.kdna.*fixture\/kdna-library/)).toBeTruthy();
    expect(openLegacyArchive).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "打开旧版档案" }));
    fireEvent.click(await screen.findByRole("button", { name: "旧资料问题" }));
    expect(await screen.findByText("归档中的旧对话正文")).toBeTruthy();
    expect(getLegacyArchiveConversation).toHaveBeenCalledWith("fixture-copy", "shared-id");
    expect(screen.queryByRole("textbox")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "返回当前资料" }));
    expect(closeLegacyArchive).toHaveBeenCalledWith("fixture-copy");
    expect(screen.queryByText("归档中的旧对话正文")).toBeNull();
    expect(screen.getByText("/fixture/current")).toBeTruthy();
    expect((screen.getByRole("button", { name: "打开旧版档案" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => finishClose({ ok: true }));
    await waitFor(() => expect((screen.getByRole("button", { name: "打开旧版档案" }) as HTMLButtonElement).disabled).toBe(false));
  });

  it("shows work-file status when there is no separate conversation archive", async () => {
    vi.mocked(getLegacyArchiveStatus).mockResolvedValue({ ...status, state: "missing" });

    render(<LegacyArchiveSection />);
    expect(await screen.findByText("旧版目录中未找到独立的会话索引。")).toBeTruthy();
    expect(screen.getByText(/已找到目录.*fixture\/work-files/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "打开旧版档案" })).toBeNull();
  });
});
