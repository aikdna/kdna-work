import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { KdnaFileCollection } from "./KdnaFileCollection";
import { PageShell } from "./PageShell";

type FixtureFile = { path: string; name: string; relative?: string; size_bytes?: number };
type Fixture = {
  files: FixtureFile[];
  catalog?: { asset_id: string; version: string; title: string; summary: string; domain: string }[];
  filesFail?: boolean;
  catalogFail?: boolean;
  workspace?: string | null;
};

const file = { path: "/ws/标准.kdna", name: "标准.kdna", relative: "标准.kdna", size_bytes: 12 };

function stubCollection(fixture: Fixture) {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const path = String(url);
    if (path.includes("/v1/kdna/assets")) {
      if (fixture.filesFail) throw new Error("synthetic file read failure");
      return { ok: true, json: async () => ({ assets: fixture.files }) } as Response;
    }
    if (path.includes("/v1/library/assets")) {
      if (fixture.catalogFail) throw new Error("synthetic catalog read failure");
      return { ok: true, json: async () => ({ ok: true, assets: fixture.catalog || [] }) } as Response;
    }
    if (path.includes("/v1/kdna/status")) {
      return { ok: true, json: async () => ({ workspace: fixture.workspace === undefined ? "/ws" : fixture.workspace, cli: {} }) } as Response;
    }
    if (path.includes("/v1/kdna/lineage")) {
      return { ok: true, json: async () => ({ ok: true, summary: "测试用途说明" }) } as Response;
    }
    throw new Error(`Unexpected test request: ${path}`);
  }));
}

function renderCollection(onAssetOpened = vi.fn()) {
  return render(<PageShell><KdnaFileCollection active onExit={() => {}} onAssetOpened={onAssetOpened}/></PageShell>);
}

beforeEach(async () => { await initI18n().changeLanguage("zh"); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("file collection recovery and identity", () => {
  it.each(["search", "filter"] as const)("keeps one clear action for %s with no matches during a partial read failure", async criteria => {
    stubCollection({ files: [file], catalogFail: true });
    renderCollection();
    await screen.findByTestId("kdna-collection-error");
    expect(screen.getAllByTestId("kdna-asset-row")).toHaveLength(1);

    if (criteria === "search") {
      fireEvent.change(screen.getByRole("searchbox"), { target: { value: "没有这份内容" } });
    } else {
      const toggle = screen.getByRole("button", { name: "筛选" });
      fireEvent.click(toggle);
      fireEvent.change(screen.getByRole("combobox", { name: "领域" }), { target: { value: "design" } });
      fireEvent.click(toggle);
      expect(screen.queryByRole("combobox", { name: "领域" })).toBeNull();
    }

    expect(screen.queryAllByTestId("kdna-asset-row")).toHaveLength(0);
    expect(screen.queryByTestId("kdna-manager-empty")).toBeNull();
    expect(screen.getAllByRole("button", { name: "清除筛选" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(screen.getAllByTestId("kdna-asset-row")).toHaveLength(1);
    expect(screen.getByRole("searchbox")).toHaveProperty("value", "");
    expect(screen.getByTestId("kdna-collection-error")).toBeTruthy();
  });

  it.each([false, true])("retains criteria controls when a refresh removes every row (read failure: %s)", async failed => {
    const fixture: Fixture = { files: [file] };
    stubCollection(fixture);
    renderCollection();
    await screen.findByTestId("kdna-asset-row");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "标准" } });
    fireEvent.click(screen.getByRole("button", { name: "筛选" }));
    fireEvent.change(screen.getByRole("combobox", { name: "访问方式" }), { target: { value: "unknown" } });

    fixture.files = [];
    fixture.filesFail = failed;
    fixture.catalogFail = failed;
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    if (failed) await screen.findByTestId("kdna-collection-error");
    else await screen.findByTestId("kdna-manager-empty");

    expect(screen.queryAllByTestId("kdna-asset-row")).toHaveLength(0);
    expect(screen.getByRole("searchbox")).toHaveProperty("value", "标准");
    expect(screen.getByRole("combobox", { name: "访问方式" })).toHaveProperty("value", "unknown");
    expect(screen.getAllByRole("button", { name: "清除筛选" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(screen.queryByRole("searchbox")).toBeNull();
    if (failed) {
      expect(screen.getByTestId("kdna-collection-error")).toBeTruthy();
      expect(screen.queryByTestId("kdna-manager-empty")).toBeNull();
    } else {
      expect(screen.getByTestId("kdna-manager-empty").textContent).toContain("还没有可查看的本机 KDNA");
    }
  });

  it.each(["/ws/", null])("distinguishes equal filenames by relative location while preserving other descriptions (workspace: %s)", async workspace => {
    const opened = vi.fn();
    stubCollection({
      workspace,
      files: [
        { path: "/ws/甲/标准.kdna", name: "标准.kdna", relative: "甲/标准.kdna" },
        { path: "/ws/乙/标准.kdna", name: "标准.kdna", relative: "乙/标准.kdna" },
        { path: "/ws-other/标准.kdna", name: "标准.kdna" },
        { path: "/ws/其他.kdna", name: "其他.kdna", relative: "其他.kdna" },
      ],
      catalog: [{ asset_id: "record", version: "1.0", title: "已有记录", summary: "保留已有用途说明", domain: "research" }],
    });
    renderCollection(opened);
    await waitFor(() => expect(screen.getAllByTestId("kdna-asset-row")).toHaveLength(5));
    const list = screen.getByRole("list");
    expect(within(list).getByRole("button", { name: "标准 甲/标准.kdna" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: "标准 乙/标准.kdna" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: "标准 /ws-other/标准.kdna" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: "其他 点开查看用途与文件信息" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: "已有记录 保留已有用途说明" })).toBeTruthy();
    expect(list.textContent).not.toContain("/ws/甲/");

    fireEvent.click(within(list).getByRole("button", { name: "标准 乙/标准.kdna" }));
    expect(opened).toHaveBeenCalledWith({ path: "/ws/乙/标准.kdna", name: "标准" });
    await screen.findByText("测试用途说明");
    fireEvent.click(screen.getByRole("button", { name: "返回文件列表" }));
    expect(screen.getByRole("button", { name: "标准 乙/标准.kdna" })).toBeTruthy();
  });
});
