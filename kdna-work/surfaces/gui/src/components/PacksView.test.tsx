// PacksView — read-only packs/library browser: official packs list, installed
// library assets, and honest empty states (no packs / no library assets).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { PacksView } from "./PacksView";
import { initI18n } from "../i18n";

initI18n(); // zh default so t() resolves real strings (and no NO_I18NEXT_INSTANCE warning)

vi.mock("../api", () => ({
  packsList: vi.fn(),
  libraryAssets: vi.fn(),
  libraryFacets: vi.fn(),
  libraryToClean: vi.fn(),
  getMcpServers: vi.fn(),
}));

import { getMcpServers, libraryAssets, libraryFacets, libraryToClean, packsList } from "../api";

const packsListMock = packsList as ReturnType<typeof vi.fn>;
const libraryAssetsMock = libraryAssets as ReturnType<typeof vi.fn>;
const libraryFacetsMock = libraryFacets as ReturnType<typeof vi.fn>;
const libraryToCleanMock = libraryToClean as ReturnType<typeof vi.fn>;
const getMcpServersMock = getMcpServers as ReturnType<typeof vi.fn>;

const PACKS = [
  { name: "code-review", vertical: "代码评审", version: "0.2.0", asset_id: "kdna:pack:code-review", description: "代码评审私规" },
  { name: "email-triage", vertical: "邮件分拣", version: "0.2.0", asset_id: "kdna:pack:email-triage", description: "邮件分拣私规" },
];

const ASSETS = [
  { asset_id: "kdna:pack:code-review", version: "0.2.0", title: "代码评审私规", summary: "x", domain: "code-review", language: "zh", keywords: [], state: "enabled", source: "official-pack" },
];

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

beforeEach(() => {
  libraryFacetsMock.mockResolvedValue({ ok: true, facet: "domain", facet_data: {} });
  libraryToCleanMock.mockResolvedValue({ ok: true, idle_days: 7, to_clean: [] });
  getMcpServersMock.mockResolvedValue([]);
});

describe("PacksView", () => {
  it("lists official packs and library assets (library browsed via facets)", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: PACKS });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: ASSETS });
    // the library section IS the facet view: domain tab buckets the assets
    libraryFacetsMock.mockResolvedValue({
      ok: true,
      facet: "domain",
      facet_data: { "code-review": ASSETS },
    });
    render(<PacksView onOpenPack={() => {}} />);
    await screen.findByTestId("pack-row-code-review");
    expect(screen.getByTestId("pack-row-email-triage")).toBeTruthy();
    expect(screen.getAllByText("代码评审私规").length).toBeGreaterThanOrEqual(1);
    await screen.findByTestId("facet-rows-domain");
    expect(screen.getByTestId("packs-library")).toBeTruthy();
  });

  it("shows the empty state when there are no packs", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: [] });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    render(<PacksView onOpenPack={() => {}} />);
    await screen.findByTestId("packs-official-empty");
    expect(screen.getByTestId("packs-library-empty")).toBeTruthy();
  });

  it("opens a pack detail on row click", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: PACKS });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    const open = vi.fn();
    render(<PacksView onOpenPack={open} />);
    fireEvent.click(await screen.findByTestId("pack-row-code-review"));
    expect(open).toHaveBeenCalledWith("code-review");
  });

  it("renders the facet archive section with five tabs and honest empty state", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: [] });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    render(<PacksView onOpenPack={() => {}} />);
    await screen.findByTestId("packs-facets-tabs");
    for (const f of ["domain", "time", "frequency", "source", "soul"]) {
      expect(screen.getByTestId(`facet-tab-${f}`)).toBeTruthy();
    }
    // the default domain tab is empty → honest empty state
    expect(screen.getByTestId("packs-to-clean-empty")).toBeTruthy();
  });

  it("shows facet members for the soul layer", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: [] });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    const soulAsset = {
      asset_id: "kdna:soul:1", version: "0.1.0", title: "灵魂判断", domain: "core",
      state: "enabled", source: "local", lifecycle: "soul", soul: true,
      usage: { last_used: null, use_count: 1 },
    };
    libraryFacetsMock.mockImplementation((facet: string) =>
      Promise.resolve(
        facet === "soul"
          ? { ok: true, facet: "soul", facet_data: [soulAsset] }
          : { ok: true, facet: facet ?? "domain", facet_data: {} },
      ),
    );
    render(<PacksView onOpenPack={() => {}} />);
    fireEvent.click(await screen.findByTestId("facet-tab-soul"));
    await screen.findByTestId("facet-rows-soul");
    expect(screen.getAllByText("灵魂判断").length).toBeGreaterThanOrEqual(1);
  });

  it("shows to-be-cleaned one-shot assets", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: [] });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    libraryToCleanMock.mockResolvedValue({
      ok: true,
      idle_days: 7,
      to_clean: [{ asset_id: "kdna:one:1", version: "0.1.0", title: "一次性判断", domain: "email-triage", state: "enabled", source: "local", lifecycle: "one-shot" }],
    });
    render(<PacksView onOpenPack={() => {}} />);
    await screen.findByTestId("packs-to-clean-list");
    expect(screen.getAllByText("一次性判断").length).toBeGreaterThanOrEqual(1);
  });

  it("shows the tool shelf with configured MCP servers and trust badges", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: [] });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    getMcpServersMock.mockResolvedValue([
      { name: "local_fs", enabled: true, transport: "stdio", requires_approval: true, trust: "gated", status: "configured", tool_count: 2, stdio_command: "npx -y @x/fs", config: {} },
      { name: "gw", enabled: true, transport: "http", requires_approval: false, trust: "trusted", status: "connected", tool_count: 5, config: {} },
    ]);
    render(<PacksView onOpenPack={() => {}} />);
    await screen.findByTestId("packs-tool-shelf-list");
    expect(screen.getByTestId("packs-tool-local_fs")).toBeTruthy();
    expect(screen.getAllByText("gated").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("trusted").length).toBeGreaterThanOrEqual(1);
    // stdio command audit line is visible
    expect(screen.getByText(/npx -y @x\/fs/)).toBeTruthy();
  });

  it("shows an honest empty state when no tool servers are configured", async () => {
    packsListMock.mockResolvedValue({ ok: true, packs: [] });
    libraryAssetsMock.mockResolvedValue({ ok: true, assets: [] });
    getMcpServersMock.mockResolvedValue([]);
    render(<PacksView onOpenPack={() => {}} />);
    await screen.findByTestId("packs-tool-shelf-empty");
    expect(screen.getByTestId("packs-tool-shelf-empty")).toBeTruthy();
  });
});
