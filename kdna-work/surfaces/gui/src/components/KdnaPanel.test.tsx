import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { KdnaBrowseView } from "./KdnaBrowseView";
import { KdnaPanel } from "./KdnaPanel";
import type { KdnaWorkspaceRequest } from "./KdnaWorkspace";
import { KDNA_CLOSE_RECENT_EVENT } from "./KdnaEmbeddedReader";
import { initI18n } from "../i18n";

initI18n(); // zh default so t() resolves real strings

// Regression: the plan-load API returns { ok, engine, plan: { can_load_now, state, ... } }.
// The panel must unwrap `.plan` before reading can_load_now — otherwise the
// "确认并激活" button is always disabled and users can never complete activation.

const ASSET_PATH = "/ws/kdna-samples/judgment.kdna";
const ACTIVE_RECORD = {
  path: ASSET_PATH, name: "Persisted judgment", asset_id: "kdna:example:content-review",
  version: "1.0.0", digest: null, profile: "default", state: "active",
  activated_at: "2026-10-08T01:00:00Z", plan_summary: {}, capsule_summary: {},
};

const PLAN_LOAD_RESPONSE = {
  ok: true,
  engine: "python-core",
  plan: {
    format_version: "0.1.0",
    asset: { asset_id: "kdna:example:content-review", version: "1.0.0" },
    access: "public",
    state: "ready",
    required_action: "load",
    can_load_now: true,
    projection_policy: "minimal",
    checks: { overall_valid: true },
  },
};

function stubFetch(active = false) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method || "GET").toUpperCase();
    const u = String(url);
    if (u.includes("/v1/kdna/status")) {
      return { ok: true, json: async () => ({ workspace: "/ws", cli: { kdna: { available: true, command: ["kdna"] }, "kdna-studio": { available: false, command: [] } } }) } as Response;
    }
    if (u.includes("/v1/kdna/assets")) {
      return { ok: true, json: async () => ({ assets: [{ path: ASSET_PATH, name: "judgment.kdna", relative: "kdna-samples/judgment.kdna", size_bytes: 6531 }] }) } as Response;
    }
    if (u.includes("/v1/kdna/activation") && method === "GET") {
      return { ok: true, json: async () => ({ workspace: "/ws", store_file: "/ws/.coworker/kdna-activation.json", active: active ? ASSET_PATH : null, active_record: active ? ACTIVE_RECORD : null, assets: active ? [ACTIVE_RECORD] : [], backend: { available: true, version: "0.6.0" } }) } as Response;
    }
    if (u.includes("/v1/kdna/sample/install")) {
      return { ok: true, json: async () => ({ok:true,path:ASSET_PATH}) } as Response;
    }
    if (u.includes("/v1/kdna/plan-load")) {
      return { ok: true, json: async () => PLAN_LOAD_RESPONSE } as Response;
    }
    if (u.includes("/v1/kdna/activate")) {
      return { ok: true, json: async () => ({ ok: true, engine: "python-core" }) } as Response;
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("KdnaPanel activation gate", () => {
  it("enables 确认并激活 when plan-load reports can_load_now (plan unwrapped)", async () => {
    stubFetch();
    render(<KdnaBrowseView active onOpenCreate={() => {}} onOpenLibrary={() => {}} onOpenMcp={() => {}} onOpenLineage={() => {}} onSelect={() => {}} />);

    // Wait for the asset list to render (initial loading done).
    await waitFor(() => {
      expect(screen.getByText("judgment.kdna")).toBeTruthy();
    });

    // Select the asset → contract pipeline appears.
    fireEvent.click(screen.getByText("judgment.kdna"));
    const activateBtn = await screen.findByText("授权加载…");
    fireEvent.click(activateBtn);

    // The authorization gate appears with the confirm button ENABLED.
    const confirm = await screen.findByText("确认并激活");
    await waitFor(() => {
      expect((confirm as HTMLButtonElement).disabled).toBe(false);
    });

    // The plan highlights are rendered from the unwrapped plan object.
    expect(screen.getByText("kdna:example:content-review")).toBeTruthy();
  });
});


it("defers sample acknowledgment while hidden and routes directly to Judgment Asset Library without legacy activation", async () => {
  const calls = stubFetch();
  const handled = vi.fn();
  const view = render(<KdnaPanel active={false} openSampleKey={1} onSampleHandled={handled} />);
  expect(calls).not.toHaveBeenCalled();
  expect(handled).not.toHaveBeenCalled();
  view.rerender(<KdnaPanel active openSampleKey={1} onSampleHandled={handled} />);
  await screen.findByTestId("kdna-real-library-section");
  expect(handled).toHaveBeenCalledTimes(1);
  expect(calls.mock.calls.filter(([url]) => String(url).endsWith("/activate"))).toHaveLength(0);
});

it("mounts clean Judgment Asset Library by default without legacy browse or preview tabs", async () => {
  const calls = stubFetch(true);
  const view = render(<KdnaPanel active />);
  expect(screen.getByTestId("kdna-space").closest("[hidden]")).toBeNull();
  await screen.findByTestId("kdna-real-library-section");
  expect(screen.queryByTestId("kdna-library-tab-preview")).toBeNull();
  expect(screen.queryByTestId("kdna-library-more-tools")).toBeNull();
  expect(screen.queryByText("judgment.kdna")).toBeNull();
  view.rerender(<KdnaPanel active assetRequest={{ key: 2, view: "notes" }} />);
  await screen.findByTestId("kdna-notes-view");
  expect(screen.getByTestId("notes-ai-organize-btn")).toBeTruthy();
  expect(calls.mock.calls.some(([url]) => /\/(?:sample\/install|inspect|validate|plan-load|load|activate|deactivate|activation\/state)$/.test(String(url)))).toBe(false);
});

it("opens Soul KDNA Cognitive Mirror from library card and openSoulKey with unified 48px topbar and zero Book #1 jargon", async () => {
  stubFetch(true);
  const view = render(<KdnaPanel active />);
  await screen.findByTestId("kdna-hero-soul");
  const soulTrigger =
    screen.queryByTestId("kdna-hero-soul-open") || screen.getByTestId("kdna-hero-soul-create");
  fireEvent.click(soulTrigger);
  const soulScreen = await screen.findByTestId("soul-kdna-screen");
  expect(screen.getByTestId("soul-topbar")).toBeTruthy();
  expect(screen.getByTestId("soul-open-local-kdna")).toBeTruthy();
  expect(screen.queryByTestId("kdna-manage")).toBeNull();
  expect(soulScreen.textContent).not.toContain("Book #1");
  fireEvent.click(screen.getByTestId("soul-back-btn"));
  expect(screen.queryByTestId("soul-kdna-screen")).toBeNull();
  view.rerender(<KdnaPanel active openSoulKey={1} />);
  await screen.findByTestId("soul-kdna-screen");
  // Cross-surface FeedbackToJudgmentSheet handoff clears Soul/Notes overlay cleanly
  window.dispatchEvent(
    new CustomEvent("coworker:open-creation-studio", {
      detail: { startingPath: "interview", openingText: "从纠偏继续完善" },
    }),
  );
  await waitFor(() => expect(screen.queryByTestId("soul-kdna-screen")).toBeNull());
});

describe("KdnaPanel navigation state machine regressions", () => {
  function stubNavFetch() {
    const soulStatus = {
      ok: true,
      initialized: true,
      asset_id: "aikdna-soul-test",
      version: "1.0.0",
      topic_count: 1,
      judgment_count: 1,
      pending_candidate_count: 0,
      auto_extract: true,
      encrypted: true,
      has_soul_file: true,
      topics: [],
      candidates: [],
      export_receipts: [],
    };
    const fn = vi.fn(async (url: string) => {
      const u = String(url);
      if (u.includes("/v1/soul/status")) {
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          text: async () => JSON.stringify(soulStatus),
          json: async () => soulStatus,
        } as Response;
      }
      if (u.includes("/v1/soul/raw-read")) {
        const body = {
          ok: true,
          bytes_b64: btoa("KDNA_SOUL_BYTES"),
          filename: "soul.kdna",
          version: "1.0.0",
          sha256: "sha256:soul123",
        };
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          text: async () => JSON.stringify(body),
          json: async () => body,
        } as Response;
      }
      if (u.includes("/v1/library/encyclopedia/raw-bytes") || u.includes("/bundled")) {
        const bytes = new Uint8Array([0x4b, 0x44, 0x4e, 0x41, 0x01, 0x02, 0x03]);
        return {
          ok: true,
          status: 200,
          headers: new Headers({
            "content-type": "application/octet-stream",
            "x-kdna-filename": "kdna-whitepaper-1.0.2.zh-CN.kdna",
            "x-kdna-sha256": "sha256:wp102",
          }),
          arrayBuffer: async () => bytes.buffer,
          json: async () => ({
            ok: true,
            bytes_b64: btoa("KDNA_WP"),
            filename: "kdna-whitepaper-1.0.2.zh-CN.kdna",
            sha256: "sha256:wp102",
          }),
        } as Response;
      }
      if (u.includes("/v1/library/assets")) {
        return { ok: true, json: async () => ({ ok: true, assets: [] }) } as Response;
      }
      if (u.includes("/v1/library/personal")) {
        return { ok: true, json: async () => ({ ok: true, assets: [] }) } as Response;
      }
      if (u.includes("/v1/library/status")) {
        return { ok: true, json: async () => ({ ok: true, available: true }) } as Response;
      }
      if (u.includes("/v1/library/catalog")) {
        return { ok: true, json: async () => ({ ok: true, items: [] }) } as Response;
      }
      return { ok: true, json: async () => ({ ok: true }) } as Response;
    });
    vi.stubGlobal("fetch", fn);
    return fn;
  }

  function Harness() {
    const [req, setReq] = useState<KdnaWorkspaceRequest | undefined>(undefined);
    const [reqSeq, setReqSeq] = useState(0);
    const [currentView, setCurrentView] = useState("manage");
    const [recent, setRecent] = useState<Array<{ path: string; name: string }>>([]);
    return (
      <div>
        <button
          type="button"
          data-testid="harness-nav-library"
          onClick={() => {
            const next = reqSeq + 1;
            setReqSeq(next);
            setReq({ key: next, view: "manage" });
          }}
        >
          nav-library
        </button>
        <button
          type="button"
          data-testid="harness-open-recent-wp"
          onClick={() => {
            const next = reqSeq + 1;
            setReqSeq(next);
            setReq({ key: next, path: "kdna-whitepaper-1.0.2.zh-CN.kdna" });
          }}
        >
          open-recent-wp
        </button>
        <span data-testid="harness-view">{currentView}</span>
        <span data-testid="harness-recent-count">{recent.length}</span>
        {/* Intentionally pass a fresh inline onAssetOpened arrow every render (matches App re-renders) */}
        <KdnaPanel
          active
          assetRequest={req}
          onViewChange={setCurrentView}
          onAssetOpened={(asset) =>
            setRecent((prev) => [asset, ...prev.filter((item) => item.path !== asset.path)])
          }
        />
      </div>
    );
  }

  it("re-opens Whitepaper via Start Reading after visiting Soul KDNA + sidebar Library, and returns cleanly after sidebar Recent open (Bugs #2 & #3)", async () => {
    stubNavFetch();
    render(<Harness />);

    // 1. Open Whitepaper from Library -> Reader opens cleanly
    const startReading = await screen.findByTestId("kdna-whitepaper-open");
    fireEvent.click(startReading);
    await waitFor(() => {
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(true);
    });

    // 2. Click ← Back in Reader -> returns cleanly to Library
    fireEvent.click(screen.getByTestId("kdna-real-back"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(true);
    });

    // 3. Click View Soul KDNA -> enters SoulKdnaScreen with unified topbar & zero Book #1
    const soulBtn = await screen.findByTestId("kdna-hero-soul-open");
    fireEvent.click(soulBtn);
    const soulEl = await screen.findByTestId("soul-kdna-screen");
    expect(screen.getByTestId("soul-topbar")).toBeTruthy();
    expect(screen.getByTestId("soul-topbar-title").textContent).toContain("灵魂 KDNA");
    expect(screen.getByTestId("soul-topbar-version").textContent).toBe("v1.0.0");
    expect(screen.getByTestId("soul-open-local-kdna")).toBeTruthy();
    expect(soulEl.textContent).not.toContain("Book #1");

    // 4. Click left sidebar Judgment Asset Library -> returns to Library
    fireEvent.click(screen.getByTestId("harness-nav-library"));
    await waitFor(() => {
      expect(screen.queryByTestId("soul-kdna-screen")).toBeNull();
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
    });

    // 5. BUG #2 REGRESSION: Click Start Reading on Whitepaper again -> MUST open Reader and stay open (no flash-back!)
    fireEvent.click(screen.getByTestId("kdna-whitepaper-open"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(true);
      expect(screen.getByTestId("harness-view").textContent).toBe("reader");
    });

    // 6. Click ← Back -> returns to Library
    fireEvent.click(screen.getByTestId("kdna-real-back"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("harness-view").textContent).toBe("manage");
    });

    // 7. BUG #3 REGRESSION: Open via sidebar Recently Read -> Whitepaper
    fireEvent.click(screen.getByTestId("harness-open-recent-wp"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("harness-view").textContent).toBe("reader");
    });

    // 8. Click ← Back in Reader topbar -> MUST return to Library and NEVER snap back to Reader!
    fireEvent.click(screen.getByTestId("kdna-real-back"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(true);
      expect(screen.getByTestId("harness-view").textContent).toBe("manage");
    });
  });

  it("handles Soul -> Open in Reader -> Back -> Back, topbar tab close, sidebar close, and Soul Open Local .kdna cleanly", async () => {
    stubNavFetch();
    render(<Harness />);

    // Enter Soul KDNA -> Open in Embedded Reader -> Back returns to Soul -> Back returns to Library
    fireEvent.click(await screen.findByTestId("kdna-hero-soul-open"));
    await screen.findByTestId("soul-kdna-screen");
    fireEvent.click(await screen.findByTestId("soul-open-reader-btn"));
    await waitFor(() => {
      expect(screen.queryByTestId("soul-kdna-screen")).toBeNull();
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
      expect(screen.getByTestId("kdna-reader-tabbar").textContent).toContain("灵魂 KDNA");
      expect(screen.getByTestId("kdna-reader-tabbar").textContent).toContain("已加密");
    });
    fireEvent.click(screen.getByTestId("kdna-real-back"));
    await screen.findByTestId("soul-kdna-screen");
    fireEvent.click(screen.getByTestId("soul-back-btn"));
    await waitFor(() => {
      expect(screen.queryByTestId("soul-kdna-screen")).toBeNull();
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
    });

    // Open Whitepaper -> close open tabs via topbar × down to 0 -> cleanly returns to Library -> re-open works
    fireEvent.click(screen.getByTestId("kdna-whitepaper-open"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
    });
    while (screen.queryAllByTestId("kdna-reader-tab-close").length > 0) {
      fireEvent.click(screen.getAllByTestId("kdna-reader-tab-close")[0]);
    }
    await waitFor(() => {
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
    });

    // Re-open Whitepaper -> close via sidebar KDNA_CLOSE_RECENT_EVENT -> cleanly returns to Library -> re-open works
    fireEvent.click(screen.getByTestId("kdna-whitepaper-open"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
    });
    window.dispatchEvent(
      new CustomEvent(KDNA_CLOSE_RECENT_EVENT, { detail: { path: "kdna-whitepaper-1.0.2.zh-CN.kdna" } }),
    );
    await waitFor(() => {
      expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false);
    });
    fireEvent.click(screen.getByTestId("kdna-whitepaper-open"));
    await waitFor(() => {
      expect(screen.getByTestId("kdna-real-detail").hasAttribute("hidden")).toBe(false);
    });

    // Soul screen "Open local .kdna" button triggers the hidden file picker cleanly
    fireEvent.click(screen.getByTestId("kdna-real-back"));
    await waitFor(() => expect(screen.getByTestId("kdna-manager").hasAttribute("hidden")).toBe(false));
    fireEvent.click(await screen.findByTestId("kdna-hero-soul-open"));
    await screen.findByTestId("soul-kdna-screen");
    const fileInput = screen.getByTestId("kdna-panel-local-file-input") as HTMLInputElement;
    const clickSpy = vi.spyOn(fileInput, "click");
    fireEvent.click(screen.getByTestId("soul-open-local-kdna"));
    expect(clickSpy).toHaveBeenCalledTimes(1);
  });
});
