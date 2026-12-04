import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { WorkJudgmentControl } from "./WorkJudgmentControl";
import * as api from "../api";
import i18n, { initI18n } from "../i18n";

initI18n();

const SAMPLE_ASSETS: api.LibraryAssetEntry[] = [
  {
    asset_id: "writing.style",
    version: "1.0.0",
    title: "极简沟通写作原则",
    summary: "口播与公众号写作标准",
    domain: "writing",
    language: "zh",
    keywords: ["写作", "沟通"],
    state: "enabled",
    source: "local",
  },
  {
    asset_id: "review.code",
    version: "1.0.0",
    title: "代码架构评审准则",
    summary: "后端与前端架构评审",
    domain: "engineering",
    language: "zh",
    keywords: ["代码", "架构"],
    state: "enabled",
    source: "local",
  },
  {
    asset_id: "disabled.old",
    version: "1.0.0",
    title: "已停用的旧判断",
    summary: "不应出现在已确认列表中",
    domain: "writing",
    language: "zh",
    keywords: [],
    state: "disabled",
    source: "local",
  },
];

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  vi.spyOn(api, "libraryAssets").mockResolvedValue({
    ok: true,
    assets: SAMPLE_ASSETS,
  } as unknown as Awaited<ReturnType<typeof api.libraryAssets>>);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("WorkJudgmentControl Auto / Custom capsule", () => {
  it("defaults to Auto mode and switches to Custom pure-LLM when 0 assets are confirmed", async () => {
    const onDraft = vi.fn();
    render(<WorkJudgmentControl editable onDraft={onDraft} />);
    const autoBtn = screen.getByTestId("work-judgment-mode-auto");
    expect(autoBtn.getAttribute("aria-pressed")).toBe("true");

    // Click Custom -> opens multi-select dialog without mutating draft before Confirm
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    await waitFor(() => expect(screen.getByTestId("work-multi-asset-writing.style@1.0.0")).toBeTruthy());
    expect(onDraft).not.toHaveBeenCalled();
    // Disabled assets must not be offered in the confirmed library list
    expect(screen.queryByTestId("work-multi-asset-disabled.old@1.0.0")).toBeNull();

    // Confirm with 0 checked -> pure LLM, with NO redundant "纯大模型" chip next to the capsule
    const confirm = screen.getByTestId("work-judgment-confirm");
    expect(confirm.textContent).toContain("纯大模型运行");
    fireEvent.click(confirm);
    expect(onDraft).toHaveBeenLastCalledWith({ choice: "none" });
    const customBtn = screen.getByTestId("work-judgment-choose");
    expect(customBtn.getAttribute("aria-pressed")).toBe("true");
    expect(customBtn.textContent).toContain("自定义");
    expect(screen.queryByText(/纯大模型/)).toBeNull();

    // Clicking Custom again while in Custom (0 assets) re-opens the asset picker
    fireEvent.click(customBtn);
    expect(await screen.findByTestId("work-multi-asset-writing.style@1.0.0")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));

    // Switch back to Auto
    fireEvent.click(screen.getByTestId("work-judgment-mode-auto"));
    expect(onDraft).toHaveBeenLastCalledWith({ choice: "auto" });
  });

  it("supports multi-selecting multiple confirmed assets in Custom mode", async () => {
    const onDraft = vi.fn();
    render(<WorkJudgmentControl editable onDraft={onDraft} />);

    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    const first = await screen.findByTestId("work-multi-asset-writing.style@1.0.0");
    const second = await screen.findByTestId("work-multi-asset-review.code@1.0.0");
    fireEvent.click(first.querySelector("button.wj-asset-main")!);
    fireEvent.click(second.querySelector("button.wj-asset-main")!);

    const confirm = screen.getByTestId("work-judgment-confirm");
    expect(confirm.textContent).toContain("使用已选（2 份）");
    fireEvent.click(confirm);

    expect(onDraft).toHaveBeenLastCalledWith(
      expect.objectContaining({
        choice: {
          selections: [
            { asset_id: "writing.style", asset_version: "1.0.0", judgment_ids: ["*"] },
            { asset_id: "review.code", asset_version: "1.0.0", judgment_ids: ["*"] },
          ],
        },
      }),
    );
    expect(screen.getByTestId("work-judgment-read").textContent).toContain("已选 2 份");
  });

  it("keeps Auto mode intact when opening Custom and clicking Cancel or Close", async () => {
    const onDraft = vi.fn();
    render(<WorkJudgmentControl editable onDraft={onDraft} />);
    const autoBtn = screen.getByTestId("work-judgment-mode-auto");
    expect(autoBtn.getAttribute("aria-pressed")).toBe("true");

    // Open Custom picker from Auto -> must NOT mutate draft to "none" yet
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    const first = await screen.findByTestId("work-multi-asset-writing.style@1.0.0");
    expect(onDraft).not.toHaveBeenCalled();
    expect(autoBtn.getAttribute("aria-pressed")).toBe("true");

    // Toggle an item inside the modal, then click Cancel -> Auto stays active, onDraft never called
    fireEvent.click(first.querySelector("button.wj-asset-main")!);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onDraft).not.toHaveBeenCalled();
    expect(screen.getByTestId("work-judgment-mode-auto").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("work-judgment-choose").getAttribute("aria-pressed")).toBe("false");

    // Open again and close via the modal X button -> Auto still remains active
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    await screen.findByTestId("work-multi-asset-writing.style@1.0.0");
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onDraft).not.toHaveBeenCalled();
    expect(screen.getByTestId("work-judgment-mode-auto").getAttribute("aria-pressed")).toBe("true");
  });

  it("preserves prior Custom selection when reopening picker and clicking Cancel", async () => {
    const onDraft = vi.fn();
    render(<WorkJudgmentControl editable onDraft={onDraft} />);

    // Select 1 asset and confirm
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    const first = await screen.findByTestId("work-multi-asset-writing.style@1.0.0");
    fireEvent.click(first.querySelector("button.wj-asset-main")!);
    fireEvent.click(screen.getByTestId("work-judgment-confirm"));
    expect(onDraft).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("work-judgment-read").textContent).toContain("极简沟通写作原则");

    // Reopen picker, check a second asset, then Cancel -> original 1-asset selection stays intact
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    const second = await screen.findByTestId("work-multi-asset-review.code@1.0.0");
    fireEvent.click(second.querySelector("button.wj-asset-main")!);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(onDraft).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("work-judgment-read").textContent).toContain("极简沟通写作原则");
  });

  it("renders read-only receipts for Auto (with auto-loaded assets), multi-selected, and pure-LLM tasks", () => {
    const { rerender } = render(
      <WorkJudgmentControl
        editable={false}
        onDraft={() => {}}
        receipt={{ mode: "none", explicit: true }}
      />,
    );
    expect(screen.getByTestId("work-judgment-receipt").textContent).toContain("纯大模型");

    rerender(
      <WorkJudgmentControl
        editable={false}
        onDraft={() => {}}
        receipt={{
          mode: "auto",
          explicit: true,
          loaded_assets: [
            {
              mode: "selected",
              selection: { asset_id: "writing.style", asset_version: "1.0.0", judgment_ids: ["j1"] },
              asset: {
                asset_id: "writing.style",
                version: "1.0.0",
                title: "极简沟通写作原则",
                state: "enabled",
                asset_sha256: "sha256:abc",
              },
            },
          ],
        }}
      />,
    );
    expect(screen.getByTestId("work-judgment-read").textContent).toContain("自动 · 极简沟通写作原则");

    rerender(
      <WorkJudgmentControl
        editable={false}
        onDraft={() => {}}
        receipt={{
          mode: "selected",
          multi: true,
          assets: [
            { asset_id: "writing.style", version: "1.0.0", title: "极简沟通写作原则", state: "enabled", asset_sha256: "sha256:1" },
            { asset_id: "review.code", version: "1.0.0", title: "代码架构评审准则", state: "enabled", asset_sha256: "sha256:2" },
          ],
        }}
      />,
    );
    expect(screen.getByTestId("work-judgment-read").textContent).toContain("已选 2 份判断");
  });

  it("fetches built-in KDNA assets with includeBuiltin+lang, displays 内置 badge, and allows selecting KDNA Whitepaper", async () => {
    const builtinWhitepaper: api.LibraryAssetEntry = {
      asset_id: "asset:kdna-whitepaper",
      version: "1.0.2",
      title: "KDNA 白皮书",
      summary: "系统了解 KDNA 判断资产的设计理念与规范",
      domain: "methodology",
      language: "zh-CN",
      keywords: ["KDNA", "白皮书"],
      state: "enabled",
      source: "builtin",
      builtin: true,
      official: true,
    };
    const spy = vi.spyOn(api, "libraryAssets").mockResolvedValue({
      ok: true,
      assets: [builtinWhitepaper],
    } as unknown as Awaited<ReturnType<typeof api.libraryAssets>>);

    const onDraft = vi.fn();
    render(<WorkJudgmentControl editable onDraft={onDraft} />);
    fireEvent.click(screen.getByTestId("work-judgment-choose"));

    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith({ includeBuiltin: true, lang: "zh-CN" }),
    );
    const row = await screen.findByTestId("work-multi-asset-asset:kdna-whitepaper@1.0.2");
    expect(row.textContent).toContain("KDNA 白皮书");
    expect(screen.getByTestId("work-multi-builtin-asset:kdna-whitepaper@1.0.2").textContent).toBe("内置");

    fireEvent.click(row.querySelector("button.wj-asset-main")!);
    fireEvent.click(screen.getByTestId("work-judgment-confirm"));
    expect(onDraft).toHaveBeenLastCalledWith(
      expect.objectContaining({
        choice: {
          asset_id: "asset:kdna-whitepaper",
          asset_version: "1.0.2",
          judgment_ids: ["*"],
        },
      }),
    );
  });
});
