import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { libraryAssets, libraryNativeRead, type LibraryAssetEntry } from "../api";
import type { TaskJudgmentReference } from "../types";
import { TaskJudgmentPicker } from "./TaskJudgmentPicker";

vi.mock("../api", () => ({ getTasks: vi.fn(), libraryAssets: vi.fn(), libraryNativeRead: vi.fn() }));
initI18n();

const title = "纸质杂志归还约定";
const asset = (asset_id: string, version: string, source: string, extra: Partial<LibraryAssetEntry> = {}): LibraryAssetEntry =>
  ({ asset_id, version, source, title, summary: "", domain: "", language: "zh", keywords: [], state: "enabled", ...extra });

function renderPicker(reference: TaskJudgmentReference, entries: LibraryAssetEntry[]) {
  vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: entries });
  return render(
    <TaskJudgmentPicker reference={reference} maxJudgmentIds={1} testPrefix="test-judgment" onChange={() => {}}>
      {choice => <output data-testid="choice">{choice === undefined ? "" : JSON.stringify(choice)}</output>}
    </TaskJudgmentPicker>,
  );
}

describe("TaskJudgmentPicker named version requests", () => {
  beforeEach(() => vi.resetAllMocks());
  afterEach(cleanup);

  it("shows the numbered version that was missing and lets the user explicitly choose another", async () => {
    renderPicker({ title, version_mode: "exact", version: "1.9.0" }, [
      asset("asset:older", "1.0.0", "official-pack"),
    ]);
    expect(await screen.findByText(/本机库里没有《纸质杂志归还约定》的 1\.9\.0 版本/)).toBeTruthy();
    expect(screen.getByTestId("choice").textContent).toBe("");
    expect(libraryNativeRead).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("radio", { name: "不使用判断" }));
    expect(screen.getByTestId("choice").textContent).toBe('"none"');
  });

  it("orders the requested title's installed versions without silently choosing between same-version sources", async () => {
    vi.mocked(libraryNativeRead).mockResolvedValue({ ok: true, catalog: [{ judgment_id: "rule", focus: "归还时间" }] });
    renderPicker({ title, version_mode: "latest" }, [
      asset("asset:unrelated", "4.0.0", "local", { title: "其他规定" }),
      asset("asset:official", "1.2.0", "official-pack"),
      asset("asset:official", "1.10.0", "official-pack"),
      asset("asset:imported", "1.10.0", "local"),
    ]);
    expect(await screen.findByText(/你指定了《纸质杂志归还约定》的最新版/)).toBeTruthy();
    const options = within(screen.getByTestId("test-judgment-assets")).getAllByRole("button");
    expect(options.map(row => row.getAttribute("data-testid"))).toEqual([
      "test-judgment-asset-asset:official@1.10.0", "test-judgment-asset-asset:imported@1.10.0",
      "test-judgment-asset-asset:official@1.2.0", "test-judgment-asset-asset:unrelated@4.0.0",
    ]);
    expect(options[0].textContent).toContain("官方资源包");
    expect(options[1].textContent).toContain("本机导入");
    expect(options.every(row => row.getAttribute("aria-pressed") === "false")).toBe(true);
    expect(libraryNativeRead).not.toHaveBeenCalled();
    fireEvent.click(options[1]);
    fireEvent.click(await screen.findByRole("radio", { name: /归还时间/ }));
    expect(libraryNativeRead).toHaveBeenCalledWith({ asset_id: "asset:imported", version: "1.10.0", mode: "catalog", budget: 1_000_000 });
    expect(JSON.parse(screen.getByTestId("choice").textContent || "")).toEqual({
      asset_id: "asset:imported", asset_version: "1.10.0", judgment_ids: ["rule"],
    });
  });

  it("keeps an unavailable draft version distinct from a newer installed version", async () => {
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [asset("asset:draft", "1.1.0", "local")] });
    const onChange = vi.fn();
    render(
      <TaskJudgmentPicker
        initialChoice={{ asset_id: "asset:draft", asset_version: "1.0.0", judgment_ids: ["rule"] }}
        maxJudgmentIds={1} testPrefix="test-judgment" onChange={onChange}
      >
        {choice => <output data-testid="choice">{choice === undefined ? "" : JSON.stringify(choice)}</output>}
      </TaskJudgmentPicker>,
    );

    const other = await screen.findByTestId("test-judgment-asset-asset:draft@1.1.0");
    expect(other.getAttribute("aria-pressed")).toBe("false");
    expect(screen.getByText(/资料库暂时无法提供当前选择/)).toBeTruthy();
    expect(screen.getByTestId("choice").textContent).toBe("");
    expect(libraryNativeRead).not.toHaveBeenCalled();
    expect(onChange).not.toHaveBeenCalled();
  });
});
