import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { KdnaRealLibrarySection } from "./KdnaRealLibrary";
import { WorkJudgmentControl } from "./WorkJudgmentControl";
import { Composer } from "./Composer";
import { Transcript } from "./Transcript";
import { SettingsView } from "./SettingsView";
import type { Item, PersonalContextTrace, ReadTrace } from "../types";

initI18n();

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Wave 1 Judgment Asset Library hero shelf, catalog, filters & uninstall", () => {
  it("renders Book #1 Soul KDNA, Book #2 bilingual Whitepaper 1.0.2, Official Exemplars Catalog, filters, and confirmed uninstall", async () => {
    const calls: { url: string; method: string; body?: unknown }[] = [];
    const domainAsset = {
      asset_id: "kdna:domain:api-design",
      version: "1.2.0",
      title: "API 设计判断",
      summary: "清晰接口契约",
      domain: "engineering",
      language: "zh",
      keywords: ["api"],
      state: "enabled",
      source: "local",
    };
    const soulAsset = {
      asset_id: "kdna:personal:soul",
      version: "1.0.0",
      title: "我的灵魂 KDNA",
      summary: "长期原则",
      domain: "personal",
      language: "zh",
      keywords: [],
      state: "enabled",
      source: "work-protected",
      protected: true,
      soul: true,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        if (url.includes("/v1/library/status")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              root: "/local/kdna",
              index_health: "ok",
              schema_version: 2,
              asset_count: 2,
              assets_dir: "/local/kdna/assets",
            }),
          } as Response;
        }
        if (url.includes("/v1/library/assets") && method === "GET") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              assets: url.includes("include_hidden=true") ? [domainAsset, soulAsset] : [domainAsset],
            }),
          } as Response;
        }
        if (url.includes("/v1/library/personal/assets")) {
          return { ok: true, json: async () => ({ ok: true, assets: [soulAsset] }) } as Response;
        }
        if (url.includes("/v1/library/catalog/download")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              entry: {
                asset_id: "kdna:official:human-writing-system",
                version: "1.0.0",
                title: "Human Writing System",
                summary: "Official exemplar",
                domain: "writing",
                language: "en",
                keywords: [],
                state: "enabled",
                source: "catalog",
                official: true,
              },
            }),
          } as Response;
        }
        if (url.includes("/v1/library/catalog")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              items: [
                {
                  slug: "human-writing-system",
                  asset_id: "kdna:official:human-writing-system",
                  version: "1.0.0",
                  title: "Human Writing System",
                  title_zh: "人味写作系统",
                  summary: "Official writing exemplar",
                  domain: "writing",
                  installed: false,
                },
                {
                  slug: "code-review-system",
                  asset_id: "kdna:official:code-review-system",
                  version: "1.0.0",
                  title: "Code Review System",
                  title_zh: "代码评审系统",
                  summary: "Official review exemplar",
                  domain: "engineering",
                  builtin: true,
                  installed: true,
                },
              ],
            }),
          } as Response;
        }
        if (url.includes("/v1/memory/consolidation/proposals")) {
          return { ok: true, json: async () => ({ ok: true, proposals: [{}, {}, {}], pending_count: 3 }) } as Response;
        }
        if (url.includes("/v1/library/assets/") && method === "DELETE") {
          return { ok: true, json: async () => ({ ok: true }) } as Response;
        }
        return { ok: true, json: async () => ({ ok: true }) } as Response;
      }),
    );

    const onOpen = vi.fn();
    render(<KdnaRealLibrarySection active onOpen={onOpen} />);

    // Hero Shelf: Soul KDNA with candidate badge & bilingual Whitepaper 1.0.2 (zero internal Book #1/2 jargon)
    const soulCard = await screen.findByTestId("kdna-hero-soul");
    expect(soulCard.textContent).toContain("灵魂 KDNA");
    expect(soulCard.textContent).not.toContain("Book #1");
    await waitFor(() => expect(soulCard.textContent).toContain("查看灵魂 KDNA"));
    await waitFor(() =>
      expect(screen.getByTestId("kdna-hero-soul-candidates").textContent).toContain("3"),
    );

    const wpCard = screen.getByTestId("kdna-hero-whitepaper");
    expect(wpCard.textContent).toContain("1.0.2");
    expect(wpCard.textContent).not.toContain("Book #2");
    fireEvent.click(screen.getByTestId("kdna-whitepaper-lang-en"));
    expect(screen.getByTestId("kdna-whitepaper-lang-en").getAttribute("aria-pressed")).toBe("true");

    // Featured Official Exemplars: built-in badge, 1-shot refresh, zero-login download
    await screen.findByTestId("kdna-catalog-badge-builtin");
    fireEvent.click(screen.getByTestId("kdna-catalog-refresh"));
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes("/v1/library/catalog?refresh=1"))).toBe(true),
    );
    fireEvent.click(screen.getByTestId("kdna-catalog-download-human-writing-system"));
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.url.includes("/v1/library/catalog/download") &&
            c.method === "POST" &&
            (c.body as { lang?: string } | undefined)?.lang === "zh-CN",
        ),
      ).toBe(true),
    );

    // Search + Unified Protection Filter pills (全部 | 公开 | 已加密)
    fireEvent.change(screen.getByTestId("kdna-library-search"), { target: { value: "API" } });
    expect(screen.getByTestId("kdna-real-asset-row").textContent).toContain("API 设计判断");
    fireEvent.change(screen.getByTestId("kdna-library-search"), { target: { value: "" } });
    fireEvent.click(screen.getByTestId("kdna-library-filter-encrypted"));
    expect(screen.queryByText("API 设计判断")).toBeNull();
    fireEvent.click(screen.getByTestId("kdna-library-filter-open"));
    expect(screen.getByTestId("kdna-real-asset-row").textContent).toContain("API 设计判断");
    fireEvent.click(screen.getByTestId("kdna-library-filter-all"));

    // Confirmed Uninstall via card overflow menu
    fireEvent.click(screen.getByTestId("kdna-card-more"));
    fireEvent.click(screen.getByTestId("kdna-real-delete"));
    expect(screen.getByRole("alertdialog")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-delete-confirm"));
    await waitFor(() =>
      expect(calls.some((c) => c.method === "DELETE" && c.url.includes("kdna%3Adomain%3Aapi-design"))).toBe(true),
    );
  });
});

describe("Wave 1 Mid-Session Switching & Encrypted Multi-Select", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/v1/library/assets")) {
          const publicAsset = {
            asset_id: "kdna:domain:review",
            version: "1.0.0",
            title: "代码评审",
            summary: "",
            domain: "engineering",
            language: "zh",
            keywords: [],
            state: "enabled",
            source: "local",
          };
          const secretAsset = {
            asset_id: "kdna:personal:secret",
            version: "1.0.0",
            title: "个人策略",
            label: "个人策略",
            summary: "",
            domain: "personal",
            language: "zh",
            keywords: [],
            state: "enabled",
            source: "work-protected",
            protected: true,
            requires_decryption: true,
            asset_sha256: `sha256:${"a".repeat(64)}`,
            protection: {
              kind: "password",
              slots: [{ index: 0, slot: "device", kdf_profile: "scrypt-sha256" }],
              has_recovery: true,
              recovery_slot_index: 1,
              key_ref: { account: "local" },
            },
          };
          return {
            ok: true,
            json: async () => ({
              ok: true,
              assets: url.includes("include_hidden=true") ? [publicAsset, secretAsset] : [publicAsset],
            }),
          } as Response;
        }
        if (url.includes("/v1/tasks/protected-authorization/preview")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              target_provider: "openai",
              target_model: "gpt-5",
              unlock: {
                device_key_available: true,
                has_recovery: true,
                recovery_slot_index: 1,
                slots: [{ index: 0, slot: "device", kdf_profile: "scrypt-sha256" }],
              },
            }),
          } as Response;
        }
        if (url.includes("/v1/tasks/protected-authorization/verify")) {
          return { ok: true, json: async () => ({ ok: true, verified: true }) } as Response;
        }
        return { ok: true, json: async () => ({ ok: true }) } as Response;
      }),
    );
  });

  it("allows mid-session switching even when a Turn-1 receipt is present, and supports encrypted + domain multi-select", async () => {
    const onDraft = vi.fn();
    render(
      <WorkJudgmentControl
        editable
        allowProtected
        targetModel="openai:gpt-5"
        receipt={{
          mode: "auto",
          loaded_assets: [],
        }}
        onDraft={onDraft}
      />,
    );

    // Mid-session switching: capsule stays editable even with an existing receipt.
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    const dialog = await screen.findByRole("dialog");

    // Check domain asset + encrypted personal asset together without ejecting out of multi-select.
    const domainRow = await within(dialog).findByTestId("work-multi-asset-kdna:domain:review@1.0.0");
    fireEvent.click(within(domainRow).getByRole("button", { name: /代码评审/ }));
    const protRow = await within(dialog).findByTestId("work-multi-asset-kdna:personal:secret@1.0.0");
    fireEvent.click(within(protRow).getByRole("button", { name: /个人策略/ }));

    // Inline authorization modal opens for the encrypted asset.
    await screen.findByTestId("protected-auth-modal");
    fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
    fireEvent.click(screen.getByTestId("protected-auth-confirm"));

    await waitFor(() =>
      expect(screen.queryByTestId("protected-auth-modal")).toBeNull(),
    );
    await waitFor(() =>
      expect(
        screen.getByTestId("work-multi-authorized-kdna:personal:secret@1.0.0"),
      ).toBeTruthy(),
    );

    // Confirm multi-select -> emits both assets + protectedAuthorizations!
    fireEvent.click(screen.getByTestId("work-judgment-confirm"));
    expect(onDraft).toHaveBeenLastCalledWith(
      expect.objectContaining({
        choice: {
          selections: expect.arrayContaining([
            expect.objectContaining({ asset_id: "kdna:domain:review" }),
            expect.objectContaining({ asset_id: "kdna:personal:secret" }),
          ]),
        },
        protectedAuthorizations: expect.arrayContaining([
          expect.objectContaining({ asset_id: "kdna:personal:secret" }),
        ]),
      }),
    );
  });
});

describe("Wave 1 Ephemeral toggle, ReadTrace citations, and View Style settings", () => {
  it("renders Ephemeral toggle and banner with Soul mute and 1-click Exit in Composer", () => {
    const onToggleEphemeral = vi.fn();
    const onToggleSoulMuted = vi.fn();
    const { rerender } = render(
      <Composer
        mode="interactive"
        model="gpt-5"
        models={["gpt-5"]}
        running={false}
        connected
        onSend={vi.fn()}
        onInterrupt={vi.fn()}
        onModeChange={vi.fn()}
        onModelChange={vi.fn()}
        ephemeral={false}
        onToggleEphemeral={onToggleEphemeral}
        soulMuted={false}
        onToggleSoulMuted={onToggleSoulMuted}
      />,
    );
    expect(screen.queryByTestId("ephemeral-banner")).toBeNull();
    fireEvent.click(screen.getByTestId("composer-ephemeral-toggle"));
    expect(onToggleEphemeral).toHaveBeenCalledOnce();

    rerender(
      <Composer
        mode="interactive"
        model="gpt-5"
        models={["gpt-5"]}
        running={false}
        connected
        onSend={vi.fn()}
        onInterrupt={vi.fn()}
        onModeChange={vi.fn()}
        onModelChange={vi.fn()}
        ephemeral
        onToggleEphemeral={onToggleEphemeral}
        soulMuted={false}
        onToggleSoulMuted={onToggleSoulMuted}
      />,
    );
    const banner = screen.getByTestId("ephemeral-banner");
    expect(banner).toBeTruthy();
    expect(banner.className).toContain("composer-ephemeral-banner");
    expect(banner.className).not.toContain("max-w-3xl");
    expect(banner.textContent).toContain("临时对话 · 不记录记忆，仅参考灵魂");
    expect(banner.textContent).not.toContain("Soul");
    expect(screen.getByTestId("ephemeral-soul-mute-toggle").textContent).toBe("静音灵魂");
    expect(screen.getByTestId("ephemeral-exit").textContent).toBe("退出");
    fireEvent.click(screen.getByTestId("ephemeral-soul-mute-toggle"));
    expect(onToggleSoulMuted).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByTestId("ephemeral-exit"));
    expect(onToggleEphemeral).toHaveBeenCalledTimes(2);

    rerender(
      <Composer
        mode="interactive"
        model="gpt-5"
        models={["gpt-5"]}
        running={false}
        connected
        onSend={vi.fn()}
        onInterrupt={vi.fn()}
        onModeChange={vi.fn()}
        onModelChange={vi.fn()}
        ephemeral
        onToggleEphemeral={onToggleEphemeral}
        soulMuted
        onToggleSoulMuted={onToggleSoulMuted}
      />,
    );
    expect(screen.getByTestId("ephemeral-banner").textContent).toContain("临时对话 · 不记录记忆，已静音灵魂");
    expect(screen.getByTestId("ephemeral-banner").textContent).not.toContain("Soul");
    expect(screen.getByTestId("ephemeral-soul-mute-toggle").textContent).toBe("恢复灵魂");
  });

  it("renders personal_context_trace pills, multi-asset ReadTrace, clickable verified citation cards, and unverified/truncated warnings", () => {
    const personalContextTrace: PersonalContextTrace = {
      memory_count: 2,
      memory_ids: ["mem-1", "mem-2"],
      soul_active: true,
      soul_topic_count: 4,
      ephemeral: false,
    };
    const readTrace: ReadTrace = {
      mode: "custom",
      assets: [
        {
          asset_id: "kdna:official:code-review",
          asset_version: "1.0.0",
          file_sha256: "sha256:abc",
          title: "代码评审系统",
          read_judgment_ids: ["j:boundary-first", "j:error-handling"],
          cited_judgment_ids: ["j:boundary-first"],
          unverified_citation_count: 1,
          truncated_total: 2,
        },
      ],
    };
    const items: Item[] = [
      { kind: "user", text: "请评审这段代码" },
      {
        kind: "assistant",
        text: "建议先验证边界条件。",
        personalContextTrace,
        readTrace,
      },
    ];
    const onOpenCitation = vi.fn();
    render(
      <Transcript
        items={items}
        onApprove={vi.fn()}
        onOpenCitation={onOpenCitation}
        running
        liveReadTrace={readTrace}
        livePersonalContextTrace={personalContextTrace}
      />,
    );

    // Personal context pills
    expect(screen.getAllByTestId("trace-pill-memory")[0].textContent).toContain("2");
    expect(screen.getAllByTestId("trace-pill-soul")[0]).toBeTruthy();

    // Live streaming traces + finalized trace
    expect(screen.getByTestId("turn-live-traces")).toBeTruthy();

    // Clickable verified citation card jumps to exact judgment
    const cards = screen.getAllByTestId("read-trace-citation-card");
    expect(cards[0].textContent).toContain("j:boundary-first");
    fireEvent.click(cards[0]);
    expect(onOpenCitation).toHaveBeenCalledWith({
      assetId: "kdna:official:code-review",
      version: "1.0.0",
      judgmentId: "j:boundary-first",
      title: "代码评审系统",
    });

    // Honest warnings
    expect(screen.getAllByTestId("read-trace-unverified-warn")[0]).toBeTruthy();
    expect(screen.getAllByTestId("read-trace-truncated-warn")[0]).toBeTruthy();
  });

  it("mounts ReaderViewStyleSettings inside SettingsView Appearance tab", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) }) as Response));
    render(<SettingsView />);
    const container = await screen.findByTestId("settings-reader-view-style");
    expect(container).toBeTruthy();
    expect(within(container).getByTestId("reader-view-style-aurora-laser")).toBeTruthy();
  });
});
