import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { KdnaRealLibrarySection, KdnaRealReader } from "./KdnaRealLibrary";
import { pickAssetFile } from "../tauri";
import {
  libraryAssets,
  libraryCatalog,
  libraryInstall,
  libraryNativeRead,
  libraryPersonalAssets,
  libraryProtectedImport,
  libraryProtectedInspect,
  libraryStatus,
  type LibraryAssetEntry,
} from "../api";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    libraryStatus: vi.fn(),
    libraryAssets: vi.fn(),
    libraryInstall: vi.fn(),
    libraryNativeRead: vi.fn(),
    libraryPersonalAssets: vi.fn().mockResolvedValue({ ok: true, assets: [] }),
    libraryProtectedInspect: vi.fn().mockResolvedValue({ ok: false }),
    libraryProtectedImport: vi.fn().mockResolvedValue({ ok: false }),
    libraryCatalog: vi.fn().mockResolvedValue({ ok: true, items: [] }),
    libraryEncyclopedia: vi.fn().mockResolvedValue({ ok: true, items: [] }),
    libraryUninstall: vi.fn().mockResolvedValue({ ok: true }),
  };
});
vi.mock("../tauri", async (original) => ({ ...await original<typeof import("../tauri")>(), pickAssetFile: vi.fn() }));

initI18n();
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const entry = {
  asset_id: "asset:test",
  version: "1.1.0",
  title: "Test asset",
  summary: "",
  domain: "",
  language: "",
  keywords: [],
  state: "enabled",
  source: "local",
  asset_sha256: "sha256:abc",
  tuple: { read: "kdna.read/0.7.0-candidate" },
  snapshot_id: "section-snapshot:test",
  read_status: "catalog_only",
};

const catalog = {
  ok: true,
  channel: "read_envelope",
  status: "catalog_only",
  asset: { asset_id: "asset:test", asset_version: "1.1.0" },
  snapshot_id: "section-snapshot:test",
  tuple: { read: "kdna.read/0.7.0-candidate" },
  budget: { required_bytes: "0000000000000010", actual_bytes: "0000000000000010" },
  diagnostics: [],
  catalog: [{ judgment_id: "j:one", focus: "First judgment" }],
  envelope: {
    digests: { A: { observed: "sha256:abc" } },
    content: { catalog: [{ judgment_id: "j:one", focus: "First judgment" }] },
  },
};

// Real CLI 0.43.2 closure shape: the judgment node carries focus/subject/scope,
// the body lives in a sibling result node, and method_component carries limits.
const exact = {
  ok: true,
  channel: "read_envelope",
  status: "ready",
  snapshot_id: "section-snapshot:test",
  selection: { asset_id: "asset:test", asset_version: "1.1.0", judgment_ids: ["j:one"] },
  envelope: {
    content: {
      closure: [
        {
          role: "judgment",
          target: { id: "j:one" },
          value: {
            focus: "First judgment",
            subject: { statement: "The author's weekly update preference." },
            scope: { statement: "Weekly asynchronous updates." },
            boundaries: { state: "none", value: null },
            exceptions: {
              state: "provided",
              value: ["Urgent incident response is outside scope."],
            },
            misuse: { state: "provided", value: [
              { id: "misuse:j:one:1", statement: "Treating one weekly note as an annual report." },
              { kind: "unresolved", original: "Preserve this source detail" },
            ] },
          },
        },
        {
          role: "result",
          target: { id: "j:one" },
          owner_judgment_id: "j:one",
          value: { value: { kind: "text", value: "Completed changes first." } },
        },
        {
          role: "method_component",
          target: { id: "component:j:one" },
          owner_judgment_id: "j:one",
          value: { role: "feedback", statement: "Synthetic feedback, not confirmation." },
        },
        { role: "unrecognized_node", target: { id: "x" }, value: {} },
      ],
    },
  },
};

const exactWithoutResult = {
  ...exact,
  envelope: {
    content: {
      closure: [
        {
          role: "judgment",
          target: { id: "j:one" },
          value: {
            focus: "First judgment",
            subject: { statement: "The author's weekly update preference." },
            scope: { statement: "Weekly asynchronous updates." },
          },
        },
      ],
    },
  },
};

// Minimal selected-closure fields of the pinned Work-authored 1.0.0 asset as read by CLI 0.46.0.
const readingRoomEntry = {
  ...entry, title: "阅览室借阅与归还规范", version: "1.0.0",
  asset_id: "asset:work:6ce8de73-d9e7-4dd4-9010-6319f85bb344",
};
const readingRoomJudgment = "material-judgment-1";
const readingRoomDigest = "sha256:1850b0695464404b1a52fad59202223fea3e92536884e9e6a86e4c4ac3c2d46d";
const limitKey = "work:limit:af39337850a55c3615a594f08f32e5f33aa6fdcde6ce45f4f5d501f20b803e7b";
const usualLimit = "到期日 17:00 前归还。";
const closedCondition = "到期日阅览室闭馆。";
const replacementLimit = "顺延至下一开馆日 17:00 前归还。";
const readingRoomScope = { kind: "judgments", judgment_refs: [readingRoomJudgment] };
const readingRoomException = {
  id: `exception:${limitKey}`, boundary_ref: `boundary:${limitKey}`, statement: replacementLimit,
  when: { kind: "condition", id: `condition:${limitKey}` }, applies_to: readingRoomScope,
  effect: { kind: "replace_limit", replacement: {
    id: `boundary:${limitKey}:replacement`, effect: "limit", statement: replacementLimit,
    applies_to: readingRoomScope, exception_refs: [],
  } },
};
const readingRoomBoundary = {
  id: `boundary:${limitKey}`, statement: usualLimit, effect: "limit", applies_to: readingRoomScope,
  exception_refs: [readingRoomException.id],
};
const readingRoomConditionNode = {
  role: "condition", target: readingRoomException.when,
  owner: { kind: "asset", id: "uid:work:work-6ce8de73-d9e7-4dd4-9010-6319f85bb344" },
  owner_judgment_id: null,
  value: { id: readingRoomException.when.id,
    owner_ref: { kind: "exception", id: readingRoomException.id },
    expression: { kind: "interpreted", statement: closedCondition } },
};
const readingRoomCatalog = {
  ...catalog,
  asset: { asset_id: readingRoomEntry.asset_id, asset_version: readingRoomEntry.version },
  catalog: [{ judgment_id: readingRoomJudgment, focus: "借阅图书最迟何时归还？" }],
};
function readingRoomExact(conditionNode = readingRoomConditionNode) {
  return {
    ...exact, asset: readingRoomCatalog.asset,
    selection: { ...readingRoomCatalog.asset, judgment_ids: [readingRoomJudgment] },
    envelope: { content: { closure: [
      conditionNode,
      { role: "judgment", target: { kind: "judgment", id: readingRoomJudgment }, value: {
        form: "rule", focus: "借阅图书最迟何时归还？", subject: { statement: readingRoomEntry.title },
        formation_rule: { statement: "借阅图书应于到期日 17:00 前归还。" },
        boundaries: { state: "provided", value: [readingRoomBoundary] },
        exceptions: { state: "provided", value: [readingRoomException] },
      } },
      { role: "boundary", target: { kind: "boundary", id: readingRoomBoundary.id }, value: readingRoomBoundary },
      { role: "exception", target: { kind: "exception", id: readingRoomException.id }, value: readingRoomException },
      { role: "boundary", target: { kind: "boundary", id: readingRoomException.effect.replacement.id },
        value: readingRoomException.effect.replacement },
    ] } },
  };
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("Unexpected test request")));
  vi.clearAllMocks();
  vi.mocked(pickAssetFile).mockReset();
  vi.mocked(libraryInstall).mockReset();
  vi.mocked(libraryPersonalAssets).mockResolvedValue({ ok: true, assets: [] });
  vi.mocked(libraryCatalog).mockResolvedValue({ ok: true, items: [] });
  vi.mocked(libraryProtectedInspect).mockResolvedValue({ ok: false });
  vi.mocked(libraryProtectedImport).mockResolvedValue({ ok: false });
  vi.mocked(libraryStatus).mockResolvedValue({
    ok: true,
    root: "/tmp/lib",
    index_health: "ok",
    schema_version: 2,
    asset_count: 1,
    assets_dir: "/tmp/lib/assets",
  });
  vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [entry] });
  vi.mocked(libraryNativeRead).mockImplementation(async (params) =>
    params.mode === "exact_selection" ? exact : catalog,
  );
});

describe("KdnaRealLibrarySection", () => {
  it("keeps the ordinary library usable while Soul is locked and checks it only passively", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (!url.endsWith("/v1/soul/status") || init?.method) throw new Error("Unexpected test request");
      return new Response(JSON.stringify({ ok: true, initialized: true, locked: true }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const openSoul = vi.fn();
    const openAsset = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={openAsset} onOpenSoul={openSoul} />);

    const soulCard = screen.getByTestId("kdna-hero-soul");
    expect(await within(soulCard).findByText("已锁定")).toBeTruthy();
    expect(within(soulCard).queryByTestId("kdna-hero-soul-create")).toBeNull();
    fireEvent.click(within(soulCard).getByTestId("kdna-hero-soul-open"));
    expect(openSoul).toHaveBeenCalledOnce();
    await act(async () => window.dispatchEvent(new Event("coworker:soul-candidates-updated")));
    fireEvent.click(await screen.findByText(entry.title));
    expect(openAsset).toHaveBeenCalledWith(expect.objectContaining({ asset_id: entry.asset_id }));
    const soulRequests = fetchMock.mock.calls.filter(([url]) => url.includes("/v1/soul/"));
    expect(soulRequests).toHaveLength(2);
    for (const [url, init] of soulRequests) {
      expect(url).toMatch(/\/v1\/soul\/status$/);
      expect(init?.method).toBeUndefined();
    }
  });

  it("omits tech path inspector, filters duplicate Whitepaper from exemplars, hides search bar when empty, and auto-detects encrypted .kdna on import", async () => {
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [] });
    vi.mocked(libraryCatalog).mockResolvedValue({
      ok: true,
      items: [
        {
          slug: "kdna-whitepaper",
          asset_id: "asset:kdna-whitepaper",
          version: "1.0.2",
          title: "KDNA 白皮书",
          builtin: true,
        },
        {
          slug: "human-writing-system",
          asset_id: "asset:human-writing-system",
          version: "1.0.1",
          title: "Human Writing System",
          title_zh: "「活人感写作」判断系统",
          domain: "writing",
        },
        {
          slug: "code-review-system",
          asset_id: "asset:code-review-system",
          version: "1.0.2",
          title: "Code Review System",
          title_zh: "「代码审查」判断系统",
          domain: "engineering",
        },
      ],
    });
    vi.mocked(pickAssetFile).mockResolvedValue("/tmp/secret.kdna");
    vi.mocked(libraryInstall).mockResolvedValue({ ok: false, reason: "protected" });
    vi.mocked(libraryProtectedInspect).mockResolvedValue({
      ok: true,
      slots: [{ index: 0, slot: "password", kdf_profile: "scrypt-sha256" }],
      has_recovery: false,
    });
    vi.mocked(libraryProtectedImport).mockResolvedValue({
      ok: true,
      asset_id: "asset:secret",
      version: "1.0.0",
      recovery_code: "REC-CODE-ONCE-1234",
      entry: { ...entry, asset_id: "asset:secret", title: "加密策略", protected: true },
    });

    const onOpen = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} />);
    await screen.findByTestId("kdna-real-empty");

    // Technical path inspector and search toolbar must be absent when user has 0 assets.
    expect(screen.queryByTestId("kdna-library-tech-inspector")).toBeNull();
    expect(screen.queryByTestId("kdna-library-search")).toBeNull();
    expect(screen.queryByTestId("kdna-catalog-item-kdna-whitepaper")).toBeNull();
    expect(screen.getByTestId("kdna-catalog-item-human-writing-system")).toBeTruthy();
    expect(screen.getByTestId("kdna-catalog-item-code-review-system")).toBeTruthy();

    // Clicking unified + 导入 .kdna on a protected file smoothly opens unlock modal.
    fireEvent.click(screen.getByTestId("kdna-real-import"));
    const codeInput = (await screen.findByTestId("kdna-protected-import-code")) as HTMLInputElement;
    expect((screen.getByRole("checkbox", { name: "保留加密原件，供手机引用" }) as HTMLInputElement).checked).toBe(false);
    fireEvent.change(codeInput, { target: { value: "my-secret-pass" } });
    fireEvent.click(screen.getByTestId("kdna-protected-import-submit"));

    await waitFor(() =>
      expect(libraryProtectedImport).toHaveBeenCalledWith(
        expect.objectContaining({
          path: "/tmp/secret.kdna",
          password: "my-secret-pass",
          rewrap_to_vault: true,
        }),
      ),
    );
    expect(await screen.findByTestId("kdna-protected-import-recovery")).toBeTruthy();
    expect(document.body.textContent).not.toContain("my-secret-pass");
  });

  it("keeps the encrypted original when requested in the library import dialog", async () => {
    vi.mocked(pickAssetFile).mockResolvedValue("/tmp/original.kdna");
    vi.mocked(libraryInstall).mockResolvedValue({ ok: false, reason: "protected" });
    vi.mocked(libraryProtectedInspect).mockResolvedValue({
      ok: true,
      slots: [{ index: 0, slot: "primary", kdf_profile: "scrypt-sha256" }],
      has_recovery: false,
    });
    const imported = { ...entry, asset_id: "asset:original", protected: true };
    vi.mocked(libraryProtectedImport).mockResolvedValue({ ok: true, asset_id: imported.asset_id, version: imported.version, entry: imported });
    const onOpen = vi.fn();
    const onLibraryMutated = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} onLibraryMutated={onLibraryMutated} />);

    fireEvent.click(await screen.findByTestId("kdna-real-import"));
    fireEvent.click(await screen.findByRole("checkbox", { name: "保留加密原件，供手机引用" }));
    expect(screen.getByText("在本机需要解锁这份资产时，请使用原文件口令。")).toBeTruthy();
    const password = " fixture original password ";
    fireEvent.change(screen.getByTestId("kdna-protected-import-code"), { target: { value: password } });
    fireEvent.click(screen.getByRole("button", { name: "核对并导入" }));

    await waitFor(() => expect(onLibraryMutated).toHaveBeenCalledTimes(1));
    expect(libraryProtectedImport).toHaveBeenCalledExactlyOnceWith({
      path: "/tmp/original.kdna",
      password,
      slot_index: 0,
      label: undefined,
      rewrap_to_vault: false,
    });
    expect(screen.queryByTestId("kdna-protected-import-code")).toBeNull();
    expect(screen.queryByTestId("kdna-protected-import-recovery")).toBeNull();
    fireEvent.click(await screen.findByTestId("kdna-protected-import-open"));
    expect(onOpen).toHaveBeenCalledWith(imported);
  });

  it("uses the recovery slot without offering the original-preservation option", async () => {
    vi.mocked(pickAssetFile).mockResolvedValue("/tmp/recovery.kdna");
    vi.mocked(libraryInstall).mockResolvedValue({ ok: false, reason: "protected" });
    vi.mocked(libraryProtectedInspect).mockResolvedValue({
      ok: true,
      slots: [
        { index: 0, slot: "password", kdf_profile: "scrypt-sha256" },
        { index: 1, slot: "recovery", kdf_profile: "kdna.envelope.aead/0.1.0" },
      ],
      has_recovery: true,
    });
    render(<KdnaRealLibrarySection active onOpen={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("kdna-real-import"));
    const code = await screen.findByTestId("kdna-protected-import-code");
    expect(screen.queryByRole("checkbox", { name: "保留加密原件，供手机引用" })).toBeNull();
    fireEvent.change(code, { target: { value: "fixture recovery code" } });
    fireEvent.click(screen.getByRole("button", { name: "核对并导入" }));
    await waitFor(() => expect(libraryProtectedImport).toHaveBeenCalledExactlyOnceWith({
      path: "/tmp/recovery.kdna", recovery_code: "fixture recovery code", slot_index: 1, label: undefined,
    }));
  });

  it("merges open and encrypted personal assets into one unified list with access badges, filter pills, and in-place protection actions", async () => {
    const protectedAsset: LibraryAssetEntry = {
      ...entry,
      asset_id: "asset:personal:notes",
      version: "1.0.0",
      title: "私密判断",
      label: "私密判断",
      protected: true,
      source: "work-protected",
    };
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [entry] });
    vi.mocked(libraryPersonalAssets).mockResolvedValue({ ok: true, assets: [protectedAsset] });

    const onOpen = vi.fn();
    const onProtectAsset = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} onProtectAsset={onProtectAsset} />);

    await waitFor(() => expect(screen.getAllByTestId("kdna-real-asset-card")).toHaveLength(2));
    const cards = screen.getAllByTestId("kdna-real-asset-card");
    expect(cards.map((c) => c.getAttribute("data-access-kind"))).toEqual(["open", "encrypted"]);

    // Filter by 公开 vs 已加密
    fireEvent.click(screen.getByTestId("kdna-library-filter-encrypted"));
    expect(screen.getAllByTestId("kdna-real-asset-card")).toHaveLength(1);
    expect(screen.getByTestId("kdna-real-asset-row").textContent).toContain("私密判断");
    fireEvent.click(screen.getByTestId("kdna-library-filter-open"));
    expect(screen.getAllByTestId("kdna-real-asset-card")).toHaveLength(1);
    expect(screen.getByTestId("kdna-real-asset-row").textContent).toContain("Test asset");

    // In-place 启用加密保护 action on user-owned open asset card menu
    fireEvent.click(screen.getByTestId("kdna-card-more"));
    fireEvent.click(screen.getByTestId("kdna-real-enable-protection"));
    expect(onProtectAsset).toHaveBeenCalledWith(expect.objectContaining({ asset_id: "asset:test" }));
  });

  it("lets a new library start a regular import from the existing .kdna picker", async () => {
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [] });
    vi.mocked(pickAssetFile).mockResolvedValue(null);
    const onOpen = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} />);
    await screen.findByTestId("kdna-real-empty");
    const action = screen.getByTestId("kdna-real-import") as HTMLButtonElement;
    fireEvent.click(action);
    await waitFor(() => expect(pickAssetFile).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(action.disabled).toBe(false));
    expect(libraryInstall).not.toHaveBeenCalled();
    expect(onOpen).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("opens the installed version with the native reader even when another version is listed", async () => {
    vi.mocked(libraryAssets).mockResolvedValue({ok:true, assets:[{...entry,version:"2.0.0"}]});
    vi.mocked(pickAssetFile).mockResolvedValue("/tmp/white-paper.kdna");
    vi.mocked(libraryInstall).mockResolvedValue({ok:true,entry});
    function Journey() {
      const [selected,setSelected] = useState<LibraryAssetEntry>();
      return selected ? <KdnaRealReader entry={selected} onBack={() => setSelected(undefined)}/>
        : <KdnaRealLibrarySection active onOpen={setSelected}/>;
    }
    render(<Journey/>);
    expect((await screen.findByTestId("kdna-real-asset-row")).textContent).toContain("2.0.0");
    fireEvent.click(screen.getByTestId("kdna-real-import"));
    await waitFor(() => expect(libraryNativeRead).toHaveBeenCalledWith(expect.objectContaining({
      asset_id: entry.asset_id, version: entry.version, mode:"catalog",
    })));
    expect(libraryInstall).toHaveBeenCalledTimes(1);
    expect(libraryInstall).toHaveBeenCalledWith("/tmp/white-paper.kdna");
    expect(await screen.findByTestId("kdna-real-identity")).toBeTruthy();
  });

  it.each([
    ["conflict", "资料库已有相同版本，内容不同。请选择新版本的文件。"],
    ["protected", "这是受密码保护的 .kdna 文件，请输入密码或恢复码以导入。"],
    ["invalid", "文件未通过 KDNA 校验。请重新下载或选择另一份 .kdna 文件。"],
  ] as const)("explains a refused %s import and leaves the existing entry available", async (reason, message) => {
    vi.mocked(pickAssetFile).mockResolvedValue("/tmp/file.kdna");
    vi.mocked(libraryInstall).mockResolvedValue({ok:false,reason});
    vi.mocked(libraryProtectedInspect).mockResolvedValue({ ok: false });
    const onOpen = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen}/>);
    await screen.findByTestId("kdna-real-asset-row");
    const action = screen.getByTestId("kdna-real-import") as HTMLButtonElement;
    fireEvent.click(action);
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(action.disabled).toBe(false);
    expect(screen.getByTestId("kdna-real-asset-row")).toBeTruthy();
    expect(onOpen).not.toHaveBeenCalled();
    expect(libraryNativeRead).not.toHaveBeenCalled();
  });

  it("does not open a late import in another view", async () => {
    vi.mocked(pickAssetFile).mockResolvedValue("/tmp/pending.kdna");
    let finish = () => {};
    vi.mocked(libraryInstall).mockImplementation(() => new Promise(resolve => {
      finish = () => resolve({ok:true,entry});
    }));
    const onOpen = vi.fn();
    const view = render(<KdnaRealLibrarySection active onOpen={onOpen}/>);
    fireEvent.click(screen.getByTestId("kdna-real-import"));
    await waitFor(() => expect(libraryInstall).toHaveBeenCalledTimes(1));
    view.rerender(<KdnaRealLibrarySection active={false} onOpen={onOpen}/>);
    await act(async () => finish());
    expect(onOpen).not.toHaveBeenCalled();
    view.rerender(<KdnaRealLibrarySection active onOpen={onOpen}/>);
    expect((screen.getByTestId("kdna-real-import") as HTMLButtonElement).disabled).toBe(false);
  });

  it("lists real library assets with access badge and opens one", async () => {
    const onOpen = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} />);
    const row = await screen.findByTestId("kdna-real-asset-row");
    expect(row.textContent).toContain("Test asset");
    expect(row.textContent).toContain("1.1.0");
    expect(screen.getByTestId("kdna-asset-access-badge").textContent).toContain("公开");
    fireEvent.click(row);
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ asset_id: "asset:test" }));
  });

  it("shows an honest empty state", async () => {
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [] });
    render(<KdnaRealLibrarySection active onOpen={() => {}} />);
    expect(await screen.findByTestId("kdna-real-empty")).toBeTruthy();
  });

  it("refetches when a real save advances the refresh key", async () => {
    vi.clearAllMocks();
    vi.mocked(libraryStatus).mockResolvedValue({
      ok: true,
      root: "/tmp/lib",
      index_health: "ok",
      schema_version: 2,
      asset_count: 1,
      assets_dir: "/tmp/lib/assets",
    });
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [entry] });
    const { rerender } = render(
      <KdnaRealLibrarySection active refreshKey={0} onOpen={() => {}} />,
    );
    await waitFor(() => expect(libraryAssets).toHaveBeenCalledTimes(1));
    rerender(<KdnaRealLibrarySection active refreshKey={1} onOpen={() => {}} />);
    await waitFor(() => expect(libraryAssets).toHaveBeenCalledTimes(2));
  });

  it("folds multiple versions of the same asset_id into one card with switcher and task attribution", async () => {
    const oldEntry = { ...entry, version: "1.0.0", title: "周报判断" };
    const midEntry = { ...entry, version: "1.0.1", title: "周报判断" };
    const latestEntry = { ...entry, version: "1.0.2", title: "周报判断" };
    vi.mocked(libraryAssets).mockResolvedValue({ ok: true, assets: [oldEntry, latestEntry, midEntry] });

    const fetchMock = vi.fn(async (input: string) => {
      const url = new URL(String(input));
      const version = url.searchParams.get("asset_version");
      if (version === "1.0.2") {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            asset_id: "asset:test",
            asset_version: "1.0.2",
            summary: { total_tasks: 2, effective_count: 1, authorized_only_count: 1, versions: ["1.0.2"] },
            effective_tasks: [],
            authorized_only_tasks: [],
            tasks: [
              {
                task_id: "t000000000001",
                text: "整理本周发布周报",
                state: "answered",
                source: "desktop",
                asset_id: "asset:test",
                asset_version: "1.0.2",
                asset_title: "周报判断",
                asset_sha256: "sha256:abc",
                judgment_ids: ["j:one"],
                body_judgment_ids: ["j:one"],
                attribution_kind: "exact_read_effective",
                effective: true,
                attempt_count: 1,
                effective_attempt_count: 1,
                created_at: "2026-11-30T00:00:00Z",
                started_at: "2026-11-30T00:00:01Z",
                finished_at: "2026-11-30T00:00:10Z",
                last_used_at: "2026-11-30T00:00:02Z",
                snapshot_id: "section-snapshot:1",
                receipt_id: "retained-receipt:1",
                content_sha256: "sha256:1",
                prepared_block_sha256: "sha256:2",
                block_format: "kdna-task-judgment-human/1",
                block_bytes: 1200,
                result_preview: "已完成",
                rerun_payload: {
                  text: "整理本周发布周报",
                  selection: { asset_id: "asset:test", asset_version: "1.0.2", judgment_ids: ["j:one"] },
                  baseline_task_id: "t000000000001",
                  baseline_version: "1.0.2",
                },
              },
              {
                task_id: "t000000000002",
                text: "已取消的草稿任务",
                state: "cancelled",
                source: "desktop",
                asset_id: "asset:test",
                asset_version: "1.0.2",
                asset_title: "周报判断",
                asset_sha256: "sha256:abc",
                judgment_ids: ["j:one"],
                body_judgment_ids: [],
                attribution_kind: "authorized_only",
                effective: false,
                attempt_count: 0,
                effective_attempt_count: 0,
                created_at: "2026-11-30T00:05:00Z",
                started_at: "",
                finished_at: "",
                last_used_at: "2026-11-30T00:05:00Z",
                snapshot_id: "section-snapshot:2",
                receipt_id: "retained-receipt:2",
                content_sha256: "sha256:1",
                prepared_block_sha256: "sha256:2",
                block_format: "kdna-task-judgment/1",
                block_bytes: 1200,
                result_preview: "",
                rerun_payload: {
                  text: "已取消的草稿任务",
                  selection: { asset_id: "asset:test", asset_version: "1.0.2", judgment_ids: ["j:one"] },
                  baseline_task_id: "t000000000002",
                  baseline_version: "1.0.2",
                },
              },
            ],
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          asset_id: "asset:test",
          asset_version: version,
          summary: { total_tasks: 0, effective_count: 0, authorized_only_count: 0, versions: [] },
          effective_tasks: [],
          authorized_only_tasks: [],
          tasks: [],
        }),
      };
    });
    vi.stubGlobal("fetch", fetchMock);

    const onOpen = vi.fn();
    const onRerunTask = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} onRerunTask={onRerunTask} />);

    // Collapsed into a single card defaulting to newest version 1.0.2
    const rows = await screen.findAllByTestId("kdna-real-asset-row");
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain("1.0.2");
    expect(screen.getByTestId("kdna-real-version-switcher").textContent).toContain("共 3 个版本");

    // Expand bidirectional attribution for 1.0.2 via card overflow menu
    fireEvent.click(screen.getByTestId("kdna-card-more"));
    fireEvent.click(screen.getByTestId("kdna-real-attribution-toggle"));
    expect((await screen.findByTestId("kdna-real-attribution-summary")).textContent).toContain(
      "实际精读并生效 1 条 · 仅授权记录 1 条",
    );
    const taskRows = screen.getAllByTestId("kdna-real-attribution-task");
    expect(taskRows).toHaveLength(2);
    expect(taskRows[0].getAttribute("data-attribution-kind")).toBe("exact_read_effective");
    expect(taskRows[1].getAttribute("data-attribution-kind")).toBe("authorized_only");

    // Rerun button passes full comparison payload
    fireEvent.click(screen.getAllByTestId("kdna-real-attribution-rerun")[0]);
    expect(onRerunTask).toHaveBeenCalledWith(
      expect.objectContaining({
        baseline_task_id: "t000000000001",
        baseline_version: "1.0.2",
      }),
    );

    // Switch version to 1.0.0 -> updates card row, onOpen target, and attribution view
    fireEvent.change(screen.getByTestId("kdna-real-version-select"), { target: { value: "1.0.0" } });
    expect(screen.getByTestId("kdna-real-asset-row").textContent).toContain("1.0.0");
    expect(await screen.findByTestId("kdna-real-attribution-empty")).toBeTruthy();

    fireEvent.click(screen.getByTestId("kdna-real-asset-row"));
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ asset_id: "asset:test", version: "1.0.0" }));
  });
});

describe("public library install route", () => {
  it("sends the chosen path to the native validator and retains the exact idempotent entry", async () => {
    const actual = await vi.importActual<typeof import("../api")>("../api");
    const saved = {...entry,asset_sha256:"sha256:" + "a".repeat(64)};
    const fetch = vi.fn().mockResolvedValue({ok:true,json:async()=>({ok:true,already_present:true,entry:saved})});
    vi.stubGlobal("fetch",fetch);
    await expect(actual.libraryInstall("/tmp/official.kdna")).resolves.toEqual({ok:true,entry:saved});
    const [input,request] = fetch.mock.calls[0];
    expect(new URL(input).pathname).toBe("/v1/library/install");
    expect(request.method).toBe("POST");
    expect(JSON.parse(request.body)).toEqual({asset:"/tmp/official.kdna",validator:"native"});
  });

  it.each([
    [{ok:false,error:"version collision: asset:test@1.1.0 already in the library with different bytes"}, "conflict"],
    [{ok:false,code:"KDNA_PROTECTION_IMPORT_UNSUPPORTED"}, "protected"],
    [{ok:false,probe:{native:{inspection:{error:"KDNA_CLI_UNAVAILABLE"}}}}, "runtime"],
    [{ok:false,probe:{native:{catalog:{error:"invalid container"}}}}, "invalid"],
    [{ok:true,entry:{asset_id:"asset:test",version:"1.1.0"}}, "unavailable"],
  ] as const)("maps an install refusal to %s without exposing sidecar detail", async (body, reason) => {
    const actual = await vi.importActual<typeof import("../api")>("../api");
    vi.stubGlobal("fetch",vi.fn().mockResolvedValue({ok:true,json:async()=>body}));
    await expect(actual.libraryInstall("/tmp/asset.kdna")).resolves.toEqual({ok:false,reason});
  });
});

describe("KdnaRealReader", () => {
  it("shows the reading room's ordinary limit and related condition and replacement together", async () => {
    vi.mocked(libraryNativeRead).mockImplementation(async params =>
      params.mode === "exact_selection" ? readingRoomExact() : readingRoomCatalog);
    render(<KdnaRealReader entry={readingRoomEntry} onBack={() => {}} />);
    fireEvent.click(await screen.findByRole("button", {name:/借阅图书最迟何时归还/}));
    const boundary = within(await screen.findByTestId("kdna-real-boundaries"));
    expect(boundary.getByText(usualLimit)).toBeTruthy();
    const actualException = within(boundary.getByTestId("kdna-real-linked-exception"));
    expect(actualException.getByText(closedCondition)).toBeTruthy();
    expect(actualException.getByText(replacementLimit)).toBeTruthy();
    expect(screen.queryByTestId("kdna-real-unknown")).toBeNull();
  });

  it("does not attach a condition owned by another exception or present the conditional replacement as the usual limit", async () => {
    const foreign = { ...readingRoomConditionNode, value: { ...readingRoomConditionNode.value,
      owner_ref: { kind: "exception", id: "exception:other" } } };
    vi.mocked(libraryNativeRead).mockImplementation(async params =>
      params.mode === "exact_selection" ? readingRoomExact(foreign) : readingRoomCatalog);
    render(<KdnaRealReader entry={readingRoomEntry} onBack={() => {}} />);
    fireEvent.click(await screen.findByRole("button", {name:/借阅图书最迟何时归还/}));
    const boundary = within(await screen.findByTestId("kdna-real-boundaries"));
    expect(boundary.getByText(usualLimit)).toBeTruthy();
    expect(boundary.getByText("无法核对该例外及其触发条件。")).toBeTruthy();
    expect(screen.queryByText(closedCondition)).toBeNull();
    expect(screen.queryByText(replacementLimit)).toBeNull();
  });

  it("opens the first saved judgment automatically and lets readers switch only among the saved selections", async () => {
    const asset = readingRoomCatalog.asset;
    const furtherRule = { judgment_id: "closing-followup", focus: "闭馆后在哪里归还？" };
    vi.mocked(libraryNativeRead).mockImplementation(async params => {
      if (params.mode === "catalog") return { ...readingRoomCatalog,
        catalog: [{ judgment_id: "other", focus: "无关判断" }, furtherRule, ...readingRoomCatalog.catalog] };
      if (params.selection?.judgment_ids[0] === readingRoomJudgment) return readingRoomExact();
      return { ...readingRoomExact(), envelope: { content: { closure: [
        { role: "judgment", target: { kind: "judgment", id: furtherRule.judgment_id }, value: {
          form: "rule", formation_rule: { statement: "归还至阅览室前台。" },
        } },
      ] } } };
    });
    render(<KdnaRealReader entry={{...readingRoomEntry, asset_sha256: undefined}} onBack={() => {}} initialSelection={{
      ...asset, judgment_ids: [readingRoomJudgment, furtherRule.judgment_id],
    }} />);
    expect((await screen.findByTestId("kdna-real-rule")).textContent).toBe("借阅图书应于到期日 17:00 前归还。");
    expect(screen.getAllByTestId("kdna-real-catalog-row").map(row => row.textContent)).toEqual([
      `借阅图书最迟何时归还？${readingRoomJudgment}`, `${furtherRule.focus}${furtherRule.judgment_id}`,
    ]);
    fireEvent.click(screen.getByRole("button", { name:/闭馆后在哪里归还/ }));
    expect((await screen.findByTestId("kdna-real-rule")).textContent).toBe("归还至阅览室前台。");
    expect(vi.mocked(libraryNativeRead).mock.calls.map(([params]) => params.selection?.judgment_ids)).toEqual([
      undefined, [readingRoomJudgment], [furtherRule.judgment_id],
    ]);
  });

  it.each(["1.0.0", "1.0.1"])("does not substitute another judgment when the saved selection is unavailable (%s)", async version => {
    vi.mocked(libraryNativeRead).mockResolvedValue(readingRoomCatalog);
    render(<KdnaRealReader entry={readingRoomEntry} onBack={() => {}} initialSelection={{
      ...readingRoomCatalog.asset, asset_version: version,
      judgment_ids: [version === "1.0.0" ? "an-id-outside-this-catalog" : readingRoomJudgment],
    }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("无法从这个资产版本读取原选判断");
    expect(vi.mocked(libraryNativeRead).mock.calls.map(([params]) => params.mode)).toEqual(["catalog"]);
    expect(screen.queryByRole("button", { name:/借阅图书最迟何时归还/ })).toBeNull();
  });

  it.each(["catalog", "exact_selection"])("withholds the body when %s observes different bytes at the saved version", async phase => {
    const differentDigest = `sha256:${"f".repeat(64)}`;
    vi.mocked(libraryNativeRead).mockImplementation(async params => {
      if (params.mode === "catalog") return { ...readingRoomCatalog, entry: {
        asset_sha256: phase === "catalog" ? differentDigest : readingRoomDigest,
      } };
      const reply = readingRoomExact();
      return { ...reply, asset_sha256: readingRoomDigest, envelope: {
        ...reply.envelope, digests: { A: { basis: "container_bytes", observed: differentDigest } },
      } };
    });
    render(<KdnaRealReader entry={{...readingRoomEntry, asset_sha256: readingRoomDigest}} onBack={() => {}}
      initialSelection={{ ...readingRoomCatalog.asset, judgment_ids: [readingRoomJudgment] }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("原件摘要不一致");
    expect(screen.queryByText(replacementLimit)).toBeNull();
    expect(screen.queryByTestId("kdna-real-selected")).toBeNull();
    expect(vi.mocked(libraryNativeRead).mock.calls.map(([params]) => params.mode)).toEqual(
      phase === "catalog" ? ["catalog"] : ["catalog", "exact_selection"],
    );
  });

  it("reads the pinned original when its observed SHA-256 matches in both reads", async () => {
    vi.mocked(libraryNativeRead).mockImplementation(async params => ({ ...(
      params.mode === "catalog" ? readingRoomCatalog : readingRoomExact()
    ), asset_sha256: readingRoomDigest }));
    render(<KdnaRealReader entry={{...readingRoomEntry, asset_sha256: readingRoomDigest.slice(7).toUpperCase()}}
      onBack={() => {}} initialSelection={{ ...readingRoomCatalog.asset, judgment_ids: [readingRoomJudgment] }} />);
    const exception = within(await screen.findByTestId("kdna-real-linked-exception"));
    expect(exception.getByText(closedCondition)).toBeTruthy();
    expect(exception.getByText(replacementLimit)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("reports the host's file-change refusal even on a saved task without an older digest", async () => {
    const refused = { ok: false, code: "KDNA_LIBRARY_FILE_CHANGED", error: "the file changed" };
    vi.mocked(libraryNativeRead).mockResolvedValue(refused);
    render(<KdnaRealReader entry={{...readingRoomEntry, asset_sha256: undefined}} onBack={() => {}}
      initialSelection={{ ...readingRoomCatalog.asset, judgment_ids: [readingRoomJudgment] }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("原件摘要不一致");
    expect(vi.mocked(libraryNativeRead).mock.calls.map(([params]) => params.mode)).toEqual(["catalog"]);
  });

  it("shows catalog identity and a selected judgment", async () => {
    render(<KdnaRealReader entry={entry} onBack={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("kdna-real-identity")).toBeTruthy());
    expect(screen.getByTestId("kdna-real-asset-sha").textContent).toBe("sha256:abc");
    expect(screen.getByTestId("kdna-real-catalog").textContent).toContain("First judgment");
    fireEvent.click(screen.getByTestId("kdna-real-catalog-row"));
    await waitFor(() => expect(screen.getByTestId("kdna-real-selected")).toBeTruthy());
    expect(screen.getByTestId("kdna-real-compact").textContent).toContain("已读取");
    expect(screen.getByTestId("kdna-real-result").textContent).toBe("Completed changes first.");
    expect(screen.getByTestId("kdna-real-selected").textContent).toContain(
      "The author's weekly update preference.",
    );
    expect(screen.getByTestId("kdna-real-selected").textContent).toContain(
      "Weekly asynchronous updates.",
    );
    expect(screen.getByTestId("kdna-real-method").textContent).toContain(
      "Synthetic feedback, not confirmation.",
    );
    expect(screen.getByTestId("kdna-real-boundaries").textContent).toContain("未声明");
    expect(screen.getByTestId("kdna-real-exceptions").textContent).toContain(
      "Urgent incident response is outside scope.",
    );
    const misuses = within(screen.getByTestId("kdna-real-misuse"));
    expect(misuses.getAllByRole("listitem").map(item => item.textContent)).toEqual([
      "Treating one weekly note as an annual report.",
      '{"kind":"unresolved","original":"Preserve this source detail"}',
    ]);
    expect(screen.getByTestId("kdna-real-unknown").textContent).toContain("unrecognized_node");
    expect(libraryNativeRead).toHaveBeenCalledWith(
      expect.objectContaining({
        mode: "exact_selection",
        selection: {
          asset_id: "asset:test",
          asset_version: "1.1.0",
          judgment_ids: ["j:one"],
        },
      }),
    );
  });

  it("matches the selected judgment and result by exact target id", async () => {
    const multipleExact = {
      ...exact,
      envelope: {
        content: {
          closure: [
            {
              role: "judgment",
              target: { id: "j:two" },
              value: {
                focus: "Wrong focus",
                subject: { statement: "Wrong subject." },
                scope: { statement: "Wrong scope." },
              },
            },
            {
              role: "result",
              target: { id: "j:two" },
              owner_judgment_id: "j:two",
              value: { value: { value: "Wrong body" } },
            },
            {
              role: "judgment",
              target: { id: "j:one" },
              value: {
                focus: "First judgment",
                subject: { statement: "The author's weekly update preference." },
                scope: { statement: "Weekly asynchronous updates." },
                boundaries: { state: "none", value: null },
                exceptions: { state: "none", value: null },
                misuse: { state: "none", value: null },
              },
            },
            {
              role: "result",
              target: { id: "j:one" },
              owner_judgment_id: "j:one",
              value: { value: { value: "Correct body" } },
            },
            {
              role: "method_component",
              target: { id: "component:j:one" },
              owner_judgment_id: "j:one",
              value: { role: "feedback", statement: "Correct method." },
            },
            {
              role: "method_component",
              target: { id: "component:j:two" },
              owner_judgment_id: "j:two",
              value: { role: "feedback", statement: "Wrong method." },
            },
          ],
        },
      },
    };
    vi.mocked(libraryNativeRead).mockImplementation(async (params) =>
      params.mode === "exact_selection" ? multipleExact : catalog,
    );
    render(<KdnaRealReader entry={entry} onBack={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("kdna-real-catalog")).toBeTruthy());
    fireEvent.click(screen.getByTestId("kdna-real-catalog-row"));
    await waitFor(() => expect(screen.getByTestId("kdna-real-selected")).toBeTruthy());
    const selected = screen.getByTestId("kdna-real-selected");
    expect(screen.getByTestId("kdna-real-result").textContent).toBe("Correct body");
    expect(selected.textContent).toContain("First judgment");
    expect(selected.textContent).not.toContain("Wrong body");
    expect(selected.textContent).not.toContain("Wrong focus");
    expect(screen.getAllByTestId("kdna-real-method")).toHaveLength(1);
    expect(screen.getByTestId("kdna-real-method").textContent).toContain("Correct method.");
  });

  it("reads the selected formation rule and only sources linked to that judgment", async () => {
    const digest = `sha256:${"a".repeat(64)}`;
    const ruleExact = {
      ...exact, envelope: { content: { closure: [
        { role:"judgment", target:{id:"j:one"}, value:{
          form:"rule", focus:"周报先写什么？", formation_rule:{statement:"先写已确认的结果。"},
          scope:{statement:"不适用于尚未核验的事故。"},
        } },
        { role:"source", target:{id:"source:one"}, value:{identity:"已采用判断的来源", digest} },
        { role:"source", target:{id:"source:two"}, value:{identity:"邻近判断的来源"} },
        { role:"source_use", target:{id:"use:one"}, value:{target_kind:"judgment", target_ref:"j:one", source_ref:"source:one"} },
        { role:"source_use", target:{id:"use:two"}, value:{target_kind:"judgment", target_ref:"j:two", source_ref:"source:two"} },
      ] } },
    };
    vi.mocked(libraryNativeRead).mockImplementation(async params => params.mode === "exact_selection" ? ruleExact : catalog);
    render(<KdnaRealReader entry={entry} onBack={() => {}} />);
    fireEvent.click(await screen.findByTestId("kdna-real-catalog-row"));
    expect((await screen.findByTestId("kdna-real-rule")).textContent).toBe("先写已确认的结果。");
    expect(screen.getByText("不适用于尚未核验的事故。")).toBeTruthy();
    const source = screen.getByTestId("kdna-real-sources");
    expect(source.textContent).toContain("已采用判断的来源");
    expect(source.textContent).toContain(digest);
    expect(screen.queryByText("邻近判断的来源")).toBeNull();
    expect(screen.queryByTestId("kdna-real-result-unavailable")).toBeNull();
  });

  it("shows result unavailable when the sibling result node is missing", async () => {
    vi.mocked(libraryNativeRead).mockImplementation(async (params) =>
      params.mode === "exact_selection" ? exactWithoutResult : catalog,
    );
    render(<KdnaRealReader entry={entry} onBack={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("kdna-real-catalog")).toBeTruthy());
    fireEvent.click(screen.getByTestId("kdna-real-catalog-row"));
    await waitFor(() => expect(screen.getByTestId("kdna-real-result-unavailable")).toBeTruthy());
    expect(screen.queryByTestId("kdna-real-result")).toBeNull();
  });

  it.each([
    ["unavailable", { ok: false, error: "KDNA_CLI_UNAVAILABLE" }],
    ["version", { ok: false, error: "KDNA_CLI_VERSION_MISMATCH" }],
    [
      "budget",
      {
        ok: false,
        kind: "no_body_control",
        channel: "no_body_control",
        control_code: "READ_RESPONSE_BUDGET_TOO_SMALL",
        body_bytes: 0,
      },
    ],
    [
      "rejected",
      {
        ok: false,
        kind: "read_rejection",
        error: "READ_ASSET_MISMATCH",
        diagnostic: { code: "READ_ASSET_MISMATCH" },
      },
    ],
    [
      "transport",
      {
        ok: false,
        kind: "transport_failure",
        channel: "transport_failure",
        status: "READ_CORE_CAPABILITY_UNAVAILABLE",
      },
    ],
  ])("renders the %s failure distinctly", async (kind, result) => {
    vi.mocked(libraryNativeRead).mockResolvedValue(result as never);
    render(<KdnaRealReader entry={entry} onBack={() => {}} />);
    const failure = await screen.findByTestId("kdna-real-failure");
    expect(failure.getAttribute("data-failure-kind")).toBe(kind);
    expect(document.querySelector("[data-testid='kdna-real-selected']")).toBeNull();
  });
});
