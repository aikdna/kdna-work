import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import * as libraryApi from "../api";
import type { LibraryAssetEntry, RealSaveResult } from "../api";
import { initI18n } from "../i18n";
import { KdnaRealSavePanel } from "./KdnaRealSavePanel";
import type { StudioDocument, StudioSession } from "./KdnaStudioTypes";

initI18n();
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const entry: LibraryAssetEntry = {
  asset_id: "asset:work:test-1",
  version: "1.0.0",
  title: "培训复盘判断",
  summary: "",
  domain: "工作",
  language: "zh",
  keywords: [],
  state: "enabled",
  source: "work-authoring",
  file: "assets/asset.work.test-1@1.0.0.kdna",
  asset_sha256: "sha256:deadbeef",
};

const okResult: RealSaveResult = {
  ok: true,
  entry,
  asset_id: entry.asset_id,
  version: entry.version,
  file: entry.file,
  sha256: "deadbeef",
  library_root: "/tmp/kdna-library",
};

function session(overrides: Partial<StudioSession> = {}): StudioSession {
  return {
    id: "session-1",
    entry: "personal",
    intent: "测试保存",
    example: false,
    document: {
      id: "draft-1",
      title: "培训复盘判断",
      summary: "用于复盘培训筹备的判断。",
      domain: "工作",
      domains: ["工作"],
      relation: "mine",
      stage: "draft",
      version: "0.1",
      updated: "",
      author: "",
      source: "",
      issues: [
        {
          id: "opening",
          question: "筹备会先确认什么？",
          judgment: "先确认日期和讲师。",
          why: "日期决定后续安排。",
          conditions: "内部培训。",
          source: "",
        },
      ],
      changes: [],
    },
    materials: [],
    notes: [],
    ...overrides,
  };
}

function deferred() {
  let resolve!: (value: RealSaveResult) => void;
  const promise = new Promise<RealSaveResult>((done) => { resolve = done; });
  return { promise, resolve };
}

describe("KdnaRealSavePanel", () => {
  it("requests explicit withdrawal from the saved catalog and sends only the confirmed judgment", async () => {
    const saved = session();
    saved.document.realSave = {
      asset_id: entry.asset_id, version: entry.version, title: entry.title, file: "assets/asset.work.test-1@1.0.0.kdna",
      sha256: "deadbeef", saved_at: "2026-10-20T00:00:00Z",
    };
    saved.document.issues.push({ ...saved.document.issues[0], id: "unsaved", question: "尚未保存的新判断" });
    const read = vi.spyOn(libraryApi, "libraryNativeRead").mockResolvedValue({
      ok: true, catalog: [{ judgment_id: "opening", focus: "筹备会先确认什么？" }, { judgment_id: "second", focus: "如何记录结果？" }],
    });
    const onRevise = vi.fn((_doc: StudioDocument, _note: string) => Promise.resolve({
      ok: false, code: "KDNA_REVISION_WITHDRAWAL_REFERENCED",
    } satisfies RealSaveResult));
    render(
      <KdnaRealSavePanel session={saved} versions={[]} onSave={vi.fn()} onRevise={onRevise}
        onReadReal={() => {}} onClose={() => {}} />,
    );
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    expect(read).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("从新版本撤回判断"));
    const target = await screen.findByRole("checkbox", { name: /如何记录结果/ });
    expect(read).toHaveBeenCalledWith({ asset_id: entry.asset_id, version: entry.version, mode: "catalog" });
    expect(screen.queryByRole("checkbox", { name: /尚未保存的新判断/ })).toBeNull();
    fireEvent.click(target);
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    expect(onRevise).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: /确认从新版本撤回/ }));
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    expect(onRevise).toHaveBeenCalledWith(expect.objectContaining({ withdrawn_judgment_ids: ["second"] }), "");
    await waitFor(() => expect(screen.getByTestId("kdna-revise-error").textContent).toContain("仍有引用"));
    expect((target as HTMLInputElement).checked).toBe(true);
  });

  it("requires a complete replacement and reviewed scope before sending the explicit declaration", async () => {
    const sourceSession = session();
    sourceSession.entry = "materials";
    sourceSession.document.issues[0] = {
      ...sourceSession.document.issues[0],
      form: "rule", material_source_digest: `sha256:${"b".repeat(64)}`,
      question: "闭馆时如何归还？", conditions: "不适用于闭馆。",
    };
    const onSave = vi.fn((_doc: StudioDocument) => Promise.resolve(okResult));
    render(
      <KdnaRealSavePanel
        session={sourceSession}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByText("添加替代限制"));
    fireEvent.change(screen.getByLabelText("何时触发例外"), { target: { value: "当日临时闭馆" } });
    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("请完整填写");

    fireEvent.change(screen.getByLabelText("判断的适用范围"), { target: { value: "适用于现场归还，含临时闭馆。" } });
    fireEvent.change(screen.getByLabelText("通常限制"), { target: { value: "当日 17:00 前归还" } });
    fireEvent.change(screen.getByLabelText("例外时采用的限制"), { target: { value: "下一个开放日 17:00 前归还" } });
    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-real-save-receipt")).toBeTruthy());
    expect(onSave.mock.calls[0][0].issues[0]).toMatchObject({
      conditions: "适用于现场归还，含临时闭馆。",
      replacement_limit: {
        trigger: "当日临时闭馆", limit: "当日 17:00 前归还", replacement: "下一个开放日 17:00 前归还",
      },
    });
  });

  it("requests amendment for the named saved replacement only after the editor has been used", async () => {
    const saved = session();
    saved.document.realSave = {
      asset_id: entry.asset_id, version: entry.version, title: entry.title,
      file: "assets/asset.work.test-1@1.0.0.kdna", sha256: "deadbeef", saved_at: "2026-10-20T00:00:00Z",
    };
    saved.document.issues[0] = {
      ...saved.document.issues[0], question: "闭馆时何时还书？", form: "rule",
      material_source_digest: `sha256:${"b".repeat(64)}`,
      replacement_limit: { trigger: "当天闭馆", limit: "当日 17:00", replacement: "下一个开放日 17:00" },
    };
    const onRevise = vi.fn((_doc: StudioDocument, _note: string) => Promise.resolve({
      ok: false, code: "KDNA_AUTHORING_REPLACEMENT_LIMIT_CONFLICT",
    } satisfies RealSaveResult));
    render(<KdnaRealSavePanel session={saved} versions={[]} onSave={vi.fn()} onRevise={onRevise}
      onReadReal={() => {}} onClose={() => {}} />);
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    expect(screen.getByText(/闭馆时何时还书/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-revise-error")).toBeTruthy());
    expect(onRevise.mock.calls[0][0]).not.toHaveProperty("replacement_limit_edits");

    fireEvent.click(screen.getByText("修改已保存的替代限制"));
    expect((screen.getByLabelText("例外时采用的限制") as HTMLInputElement).value).toBe("下一个开放日 17:00");
    fireEvent.change(screen.getByLabelText("例外时采用的限制"), { target: { value: "下一个开放日 16:00" } });
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    await waitFor(() => expect(onRevise).toHaveBeenCalledTimes(2));
    expect(onRevise.mock.calls[1][0]).toMatchObject({
      replacement_limit_edits: ["opening"],
      issues: [{ replacement_limit: { trigger: "当天闭馆", limit: "当日 17:00", replacement: "下一个开放日 16:00" } }],
    });
    await waitFor(() => expect(screen.getByTestId("kdna-revise-error").textContent).toContain("无法在此表单安全修改"));
  });

  it("shows the real receipt only after the async create succeeds", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const pending = deferred();
    const onSave = vi.fn((_doc: StudioDocument) => pending.promise);
    const onReadReal = vi.fn();
    render(
      <KdnaRealSavePanel
        session={session()}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onReadReal={onReadReal}
        onClose={() => {}}
      />,
    );
    expect(screen.queryByText("添加替代限制")).toBeNull();

    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("kdna-save-saving")).toBeTruthy();
    expect(screen.queryByTestId("kdna-real-save-receipt")).toBeNull();

    await act(async () => pending.resolve(okResult));
    await waitFor(() => expect(screen.getByTestId("kdna-real-save-receipt")).toBeTruthy());
    expect(screen.getByTestId("kdna-real-save-asset-id").textContent).toBe(entry.asset_id);
    expect(screen.getByTestId("kdna-real-save-version").textContent).toBe("1.0.0");
    expect(screen.getByTestId("kdna-real-save-file").textContent).toBe(entry.file);
    expect(screen.getByTestId("kdna-real-save-sha").textContent).toBe("deadbeef");
    expect(screen.queryByTestId("kdna-save-confirm")).toBeNull();

    fireEvent.click(screen.getByTestId("kdna-read-saved"));
    expect(onReadReal).toHaveBeenCalledWith(entry);
    expect(setItem).not.toHaveBeenCalled();
    const doc = onSave.mock.calls[0][0];
    expect(doc.version).toBe("1.0");
    expect(doc.title).toBe("培训复盘判断");
  });

  it("keeps the form and shows a version collision", async () => {
    const onSave = vi.fn((_doc: StudioDocument) => Promise.resolve({
      ok: false,
      code: "KDNA_WORK_VERSION_COLLISION",
      error: "version collision",
    } satisfies RealSaveResult));
    render(
      <KdnaRealSavePanel
        session={session()}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );

    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-save-error")).toBeTruthy());
    expect(screen.getByTestId("kdna-save-error").textContent).toContain("已存在");
    expect(screen.getByTestId("kdna-save-confirm")).toBeTruthy();
    expect((screen.getByLabelText("作品名称") as HTMLInputElement).value).toBe("培训复盘判断");
    expect(screen.queryByTestId("kdna-real-save-receipt")).toBeNull();
  });

  it("allows saving even when materials are attached (no KDNA_WORK_ATTACHMENTS_UNSUPPORTED block)", async () => {
    const onSave = vi.fn((_doc: StudioDocument) => Promise.resolve(okResult));
    render(
      <KdnaRealSavePanel
        session={session({ materials: ["notes.txt"] })}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );

    expect(screen.queryByTestId("kdna-save-material-warning")).toBeNull();
    const save = screen.getByTestId("kdna-save-confirm") as HTMLButtonElement;
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    const receiptDisclosure = screen.getByTestId("kdna-technical-receipt") as HTMLDetailsElement;
    expect(receiptDisclosure.open).toBe(false);
  });

  it("shows the persisted receipt and opens the saved real entry", () => {
    const realSave = {
      asset_id: "asset:work:saved-1",
      version: "1.2.0",
      title: "已保存标题",
      file: "assets/asset.work.saved-1@1.2.0.kdna",
      sha256: "abc123",
      saved_at: "2026-10-20T00:00:00Z",
    };
    const onReadReal = vi.fn();
    render(
      <KdnaRealSavePanel
        session={session({ document: { ...session().document, realSave } })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={vi.fn()}
        onReadReal={onReadReal}
        onClose={() => {}}
      />,
    );

    expect(screen.getByTestId("kdna-real-save-asset-id").textContent).toBe(realSave.asset_id);
    expect(screen.getByTestId("kdna-revise-open")).toBeTruthy();
    expect(screen.queryByTestId("kdna-save-confirm")).toBeNull();
    fireEvent.click(screen.getByTestId("kdna-read-saved"));
    expect(onReadReal).toHaveBeenCalledWith(
      expect.objectContaining({ asset_id: realSave.asset_id, version: realSave.version, title: realSave.title }),
    );
  });

  it("keeps persisted revision mapping notes when the panel is rebuilt", () => {
    const realSave = {
      asset_id: "asset:work:test-1",
      version: "1.0.1",
      title: "已保存标题",
      file: "assets/asset.work.test-1@1.0.1.kdna",
      sha256: "b".repeat(64),
      revision_from: "1.0.0",
      mapping_notes: ["method_preserved:feeling", "scope_preserved:opening"],
      saved_at: "2026-10-20T00:00:00Z",
    };
    render(
      <KdnaRealSavePanel
        session={session({ document: { ...session().document, realSave } })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByTestId("kdna-revise-old-version").textContent).toContain("1.0.0");
    const notes = screen.getByTestId("kdna-revise-notes").textContent || "";
    expect(notes).toContain("method_preserved:feeling");
    expect(notes).toContain("scope_preserved:opening");
  });

  it("validates locally without calling the save path", () => {
    const onSave = vi.fn();
    render(
      <KdnaRealSavePanel
        session={session()}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.change(screen.getByLabelText("作品名称"), { target: { value: "  " } });
    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    expect(screen.getByTestId("kdna-save-error").textContent).toContain("请填写");
    expect(onSave).not.toHaveBeenCalled();
  });

  it("revises an already-saved asset into a new version and keeps the old hint", async () => {
    const realSave = {
      asset_id: "asset:work:test-1",
      version: "1.0.0",
      title: "已保存标题",
      file: "assets/asset.work.test-1@1.0.0.kdna",
      sha256: "a".repeat(64),
      saved_at: "2026-10-20T00:00:00Z",
    };
    const newEntry: LibraryAssetEntry = {
      ...entry,
      version: "1.0.1",
      file: "assets/asset.work.test-1@1.0.1.kdna",
    };
    const onRevise = vi.fn((_doc: StudioDocument, _note: string) => Promise.resolve({
      ok: true,
      entry: newEntry,
      asset_id: newEntry.asset_id,
      base_version: "1.0.0",
      version: "1.0.1",
      file: newEntry.file,
      sha256: "b".repeat(64),
      library_root: "/tmp/kdna-library",
      mappingNotes: ["scope_preserved:opening"],
    } satisfies RealSaveResult));
    render(
      <KdnaRealSavePanel
        session={session({ document: { ...session().document, realSave } })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={onRevise}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    expect(screen.getByTestId("kdna-revise-base-version").textContent).toContain("1.0.0");
    expect(screen.getByTestId("kdna-revise-withdrawal-boundary").textContent).toContain("省略的判断会保留");
    expect(screen.getByLabelText("修订说明").getAttribute("aria-describedby")).toBe(
      screen.getByTestId("kdna-revise-withdrawal-boundary").id,
    );
    expect((screen.getByLabelText("新版本号") as HTMLInputElement).value).toBe("1.0.1");
    fireEvent.change(screen.getByLabelText("修订说明"), { target: { value: "补充跨团队约束" } });
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-real-save-version").textContent).toBe("1.0.1"));
    expect(onRevise).toHaveBeenCalledWith(
      expect.objectContaining({ version: "1.0.1", title: "培训复盘判断" }),
      "补充跨团队约束",
    );
    expect(screen.getByTestId("kdna-revise-old-version").textContent).toContain("1.0.0");
    expect(screen.getByTestId("kdna-revise-notes").textContent).toContain("scope_preserved");
  });

  it("keeps the revision form and shows a base mismatch", async () => {
    const realSave = {
      asset_id: "asset:work:test-1",
      version: "1.0.0",
      title: "已保存标题",
      file: "assets/asset.work.test-1@1.0.0.kdna",
      sha256: "a".repeat(64),
      saved_at: "2026-10-20T00:00:00Z",
    };
    const onRevise = vi.fn((_doc: StudioDocument, _note: string) => Promise.resolve({
      ok: false,
      code: "KDNA_WORK_REVISION_BASE_MISMATCH",
      error: "sha mismatch",
    } satisfies RealSaveResult));
    render(
      <KdnaRealSavePanel
        session={session({ document: { ...session().document, realSave } })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={onRevise}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-revise-error")).toBeTruthy());
    expect(screen.getByTestId("kdna-revise-error").textContent).toContain("SHA");
    expect(screen.getByTestId("kdna-revise-confirm")).toBeTruthy();
    expect(screen.getByTestId("kdna-revise-base-version").textContent).toContain("1.0.0");
  });

  it("shows no-change and unmapped notes without claiming a new version", async () => {
    const realSave = {
      asset_id: "asset:work:test-1",
      version: "1.0.0",
      title: "已保存标题",
      file: "assets/asset.work.test-1@1.0.0.kdna",
      sha256: "a".repeat(64),
      saved_at: "2026-10-20T00:00:00Z",
    };
    const onRevise = vi.fn((_doc: StudioDocument, _note: string) => Promise.resolve({
      ok: false,
      code: "KDNA_WORK_REVISION_NO_CHANGES",
      mappingNotes: ["scope_preserved:opening", "method_preserved:feeling"],
    } satisfies RealSaveResult));
    render(
      <KdnaRealSavePanel
        session={session({ document: { ...session().document, realSave } })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={onRevise}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-revise-error")).toBeTruthy());
    expect(screen.getByTestId("kdna-revise-error").textContent).toContain("没有检测到实际变化");
    expect(screen.getByTestId("kdna-revise-error-notes").textContent).toContain("method_preserved");
    expect(screen.getByTestId("kdna-revise-confirm")).toBeTruthy();
    expect(screen.queryByTestId("kdna-real-save-version")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(screen.getByTestId("kdna-real-save-version").textContent).toBe("1.0.0");
  });

  it("rejects a client-side version that is not newer", async () => {
    const realSave = {
      asset_id: "asset:work:test-1",
      version: "1.0.0",
      title: "已保存标题",
      file: "assets/asset.work.test-1@1.0.0.kdna",
      sha256: "a".repeat(64),
      saved_at: "2026-10-20T00:00:00Z",
    };
    const onRevise = vi.fn();
    render(
      <KdnaRealSavePanel
        session={session({ document: { ...session().document, realSave } })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={onRevise}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    fireEvent.change(screen.getByLabelText("新版本号"), { target: { value: "1.0.0" } });
    fireEvent.click(screen.getByTestId("kdna-revise-confirm"));
    expect(screen.getByTestId("kdna-revise-error").textContent).toContain("更新的版本号");
    expect(onRevise).not.toHaveBeenCalled();
  });

  it("allows revision while materials are present without legacy attachment blocking", async () => {
    const realSave = {
      asset_id: "asset:work:test-1",
      version: "1.0.0",
      title: "已保存标题",
      file: "assets/asset.work.test-1@1.0.0.kdna",
      sha256: "a".repeat(64),
      saved_at: "2026-10-20T00:00:00Z",
    };
    const newEntry: LibraryAssetEntry = {
      ...entry,
      version: "1.0.1",
      file: "assets/asset.work.test-1@1.0.1.kdna",
    };
    const onRevise = vi.fn((_doc: StudioDocument, _note: string) =>
      Promise.resolve({
        ok: true,
        entry: newEntry,
        asset_id: newEntry.asset_id,
        base_version: "1.0.0",
        version: "1.0.1",
        file: newEntry.file,
        sha256: "c".repeat(64),
      } satisfies RealSaveResult),
    );
    render(
      <KdnaRealSavePanel
        session={session({
          document: { ...session().document, realSave },
          materials: ["notes.txt"],
        })}
        versions={[]}
        onSave={vi.fn()}
        onRevise={onRevise}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("kdna-revise-open"));
    expect(screen.queryByTestId("kdna-revise-material-warning")).toBeNull();
    const confirm = screen.getByTestId("kdna-revise-confirm") as HTMLButtonElement;
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);
    await waitFor(() => expect(onRevise).toHaveBeenCalledTimes(1));
  });

  it("exposes a partial install instead of hiding the remaining entry", async () => {
    const partialEntry = { ...entry, asset_id: "asset:work:partial", version: "1.0.0" };
    const onSave = vi.fn((_doc: StudioDocument) => Promise.resolve({
      ok: false,
      code: "KDNA_WORK_INSTALL_PARTIAL",
      entry: partialEntry,
      installed_partial: true,
    } satisfies RealSaveResult));
    render(
      <KdnaRealSavePanel
        session={session()}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    await waitFor(() => expect(screen.getByTestId("kdna-save-error")).toBeTruthy());
    const text = screen.getByTestId("kdna-save-error").textContent || "";
    expect(text).toContain("部分安装");
    expect(text).toContain("asset:work:partial");
    expect(text).toContain("1.0.0");
  });

  it("opens the explicit personal save path without calling the public create", () => {
    const onSave = vi.fn();
    const onSavePersonal = vi.fn();
    render(
      <KdnaRealSavePanel
        session={session()}
        versions={[]}
        onSave={onSave}
        onRevise={vi.fn()}
        onSavePersonal={onSavePersonal}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByTestId("kdna-save-personal").textContent).toContain("保存为个人加密资产");
    expect(screen.getByText(/判断正文加密/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-save-personal"));
    expect(onSavePersonal).toHaveBeenCalledWith(expect.objectContaining({
      title: "培训复盘判断",
    }));
    expect(onSave).not.toHaveBeenCalled();
  });

  it("displays explicit offline password warning right above confirm CTA when encrypting a domain .kdna asset", () => {
    const studioDraft = {
      draft_id: "draft-enc-1",
      title: "风控判断",
      summary: "核心风险判断",
      domain: "风控",
      language: "zh",
      starting_path: "interview" as const,
      epistemic_mode: "works" as const,
      stage: "draft" as const,
      created_at: "2026-12-03T00:00:00Z",
      updated_at: "2026-12-03T00:00:00Z",
      sources: [],
      messages: [],
      judgments: [
        {
          id: "j-1",
          focus: "高风险交易怎么判？",
          statement: "先核验资金链路。",
          reasons: [],
          applies_when: "",
          boundaries: "",
          exceptions: [],
          source_refs: [],
          adoption: "adopted" as const,
        },
      ],
    };
    render(
      <KdnaRealSavePanel
        studioDraft={studioDraft as never}
        onPublishStudio={vi.fn()}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.queryByTestId("kdna-offline-password-warning")).toBeNull();
    fireEvent.click(screen.getByTestId("kdna-save-protect-toggle"));
    const warning = screen.getByTestId("kdna-offline-password-warning");
    expect(warning.textContent).toContain("密码仅用于本地加密，AIKDNA 永不保存也无法找回，请妥善记录。");
  });

  it("enables both explicit withdrawal and replacementEditors in Studio same-work revision mode (P0-1)", async () => {
    const read = vi.spyOn(libraryApi, "libraryNativeRead").mockResolvedValue({
      ok: true,
      catalog: [
        { judgment_id: "j:keep", focus: "闭馆时如何归还？" },
        { judgment_id: "j:old", focus: "旧版过时规则" },
      ],
    });
    const onPublishStudio = vi.fn(async () => ({
      ok: true,
      asset_id: "asset:work:rev-test",
      version: "1.0.1",
      file: "assets/asset.work.rev-test@1.0.1.kdna",
      sha256: "f".repeat(64),
      entry: { ...entry, asset_id: "asset:work:rev-test", version: "1.0.1" },
    }));
    const studioDraft = {
      draft_id: "draft-rev-1",
      title: "场馆归还规则",
      summary: "场馆借还判断",
      domain: "运营",
      starting_path: "revise_or_derive" as const,
      epistemic_mode: "works" as const,
      keywords: [],
      worldview: [],
      value_order: [],
      materials: [],
      sources: [],
      research_authorized: false,
      research_plan: null,
      source_asset: {
        asset_id: "asset:work:rev-test",
        version: "1.0.0",
        title: "场馆归还规则",
        mode: "revise" as const,
        next_version: "1.0.1",
      },
      messages: [],
      pending_question_card: null,
      published_asset: null,
      updated_at: "2026-12-03T00:00:00Z",
      judgments: [
        {
          id: "j:keep",
          focus: "闭馆时如何归还？",
          statement: "当日 17:00 前归还。",
          form: "rule",
          reasons: [],
          applies_when: "现场归还",
          boundaries: "",
          exceptions: [],
          misuse: [],
          source_refs: [],
          quotes: [],
          quote_verified: true,
          adoption: "personal" as const,
        },
      ],
    };

    render(
      <KdnaRealSavePanel
        studioDraft={studioDraft as never}
        diffSummary={{
          base_asset_id: "asset:work:rev-test",
          base_version: "1.0.0",
          target_version: "1.0.1",
          added: [],
          modified: [{ id: "j:keep", focus: "闭馆时如何归还？" }],
          withdrawn: [],
          unchanged_count: 1,
          summary_lines: ["修订了场馆归还规则的例外替代限制"],
        }}
        onPublishStudio={onPublishStudio}
        onReadReal={() => {}}
        onClose={() => {}}
      />,
    );

    // Explicit withdrawal picker is enabled in Studio revision mode
    expect(screen.getByTestId("kdna-studio-revision-withdrawal")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-withdrawal-open-btn"));
    const withdrawBox = await screen.findByRole("checkbox", { name: /旧版过时规则/ });
    expect(read).toHaveBeenCalledWith({ asset_id: "asset:work:rev-test", version: "1.0.0", mode: "catalog" });
    fireEvent.click(withdrawBox);
    fireEvent.click(screen.getByRole("checkbox", { name: /确认从新版本撤回/ }));

    // Confirm diff review checkbox for same-work revision
    fireEvent.click(screen.getByTestId("kdna-save-diff-confirm"));

    // replacementEditors is also enabled for rule judgments in Studio revision mode
    fireEvent.click(screen.getByText("添加替代限制"));
    fireEvent.change(screen.getByLabelText("判断的适用范围"), { target: { value: "适用于现场归还，含临时闭馆。" } });
    fireEvent.change(screen.getByLabelText("何时触发例外"), { target: { value: "临时闭馆" } });
    fireEvent.change(screen.getByLabelText("通常限制"), { target: { value: "当日 17:00 前归还" } });
    fireEvent.change(screen.getByLabelText("例外时采用的限制"), { target: { value: "次开放日 17:00 前归还" } });

    fireEvent.click(screen.getByTestId("kdna-save-confirm"));
    await waitFor(() => expect(onPublishStudio).toHaveBeenCalledTimes(1));
    expect(onPublishStudio).toHaveBeenCalledWith(
      expect.objectContaining({
        withdrawn_judgment_ids: ["j:old"],
        replacement_limits: {
          "j:keep": {
            scope: "适用于现场归还，含临时闭馆。",
            trigger: "临时闭馆",
            limit: "当日 17:00 前归还",
            replacement: "次开放日 17:00 前归还",
          },
        },
      }),
    );
  });
});
