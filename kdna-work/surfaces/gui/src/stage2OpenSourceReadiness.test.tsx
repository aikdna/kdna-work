import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { detectSystemLanguage, getLanguage, initI18n, setLanguage } from "./i18n";
import {
  sanitizeReaderHtml,
  sanitizeReaderHtmlFallback,
} from "./components/KdnaEmbeddedReader/sanitizeReaderHtml";
import { ResultCard } from "./components/ResultCard";
import { LoginWall } from "./components/LoginWall";
import { AccountSection } from "./components/AccountSection";
import { MobilePairingPanel, type MobilePairingApi } from "./components/MobilePairingPanel";
import type { MobileDevicesSnapshot } from "./api/mobileDevices";
import * as api from "./api";
import * as wallAuth from "./api/wallAuth";

initI18n();

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  delete (globalThis as Record<string, unknown>).__TAURI__;
  localStorage.removeItem("kdna-work-language");
  localStorage.removeItem("openwork-language");
});

describe("Stage 2 P0 security hardening", () => {
  it("strips dangerous elements, style/svg/math/template vectors, tracking pixels, and non-allowlisted URLs", () => {
    const dirty = [
      '<div class="safe"><p onclick="alert(1)" style="width:42%">Hello</p>',
      '<p style="background:url(https://tracker.invalid/bg.png)">styled</p>',
      '<style>body { display: none; }</style>',
      '<script>window.__xss = 1;</script>',
      '<iframe src="https://evil.invalid" srcdoc="<script>1</script>"></iframe>',
      '<svg><animate attributeName="href" to="javascript:alert(9)" /><foreignObject><div>hi</div></foreignObject></svg>',
      '<math><mi>x</mi></math>',
      '<template><script>window.__tpl = 1;</script><img src="https://tracker.invalid/t.png" /></template>',
      '<img src="https://tracker.invalid/pixel.png" onerror="alert(2)" />',
      '<img src="file:///etc/passwd" />',
      '<a href="javascript:alert(3)">bad js</a>',
      '<a href="data:application/xhtml+xml,<html/>">bad xhtml</a>',
      '<a href="data:text/xml,<xml/>">bad xml</a>',
      '<a href="file:///etc/hosts">bad file</a>',
      '<a href="//evil.invalid/proto">bad proto-rel</a>',
      '<a href="https://example.com/docs" target="_blank">good link</a>',
      '<a href="#judgment-1">good anchor</a>',
      '<a href="mailto:hello@example.com">good mail</a>',
      '<button formaction="javascript:alert(5)">btn</button>',
      '<canvas class="specimen-chrom-canvas"></canvas></div>',
    ].join("");

    const clean = sanitizeReaderHtml(dirty);
    expect(clean).toContain("Hello");
    expect(clean).toContain('style="width:42%"');
    expect(clean).toContain('href="https://example.com/docs"');
    expect(clean).toContain('href="#judgment-1"');
    expect(clean).toContain('href="mailto:hello@example.com"');
    expect(clean).toContain("<canvas");
    for (const forbidden of [
      "<script",
      "<style",
      "<iframe",
      "<svg",
      "<math",
      "<template",
      "<animate",
      "<foreignobject",
      "onclick",
      "onerror",
      "formaction",
      "srcdoc",
      "javascript:",
      "data:application/xhtml+xml",
      "data:text/xml",
      "file:///",
      "tracker.invalid",
      "//evil.invalid",
    ]) {
      expect(clean.toLowerCase()).not.toContain(forbidden);
    }

    // Exercise the pure-string non-DOM fallback against unquoted & data-URI bypasses directly
    const fallbackDirty =
      '<style>a{}</style><svg><set to="1"/></svg><template><script>1</script></template>' +
      '<a href=javascript:alert(1) formaction=https://evil.invalid>x</a>' +
      '<a href="data:application/xhtml+xml,1">y</a>' +
      '<img src=https://tracker.invalid/p.png onerror=alert(2)>' +
      '<a href="https://example.com/ok">ok</a>';
    const fallbackClean = sanitizeReaderHtmlFallback(fallbackDirty);
    expect(fallbackClean).toContain('href="https://example.com/ok"');
    for (const forbidden of [
      "<style",
      "<svg",
      "<template",
      "<script",
      "javascript:",
      "data:application/xhtml+xml",
      "tracker.invalid",
      "formaction",
      "onerror",
    ]) {
      expect(fallbackClean.toLowerCase()).not.toContain(forbidden);
    }
  });

  it("sandboxes ResultCard slide iframe with empty sandbox and no-referrer", () => {
    const { container } = render(
      <ResultCard
        sessionId="sess-sec"
        result={{
          subject_kind: "slide",
          artifact_path: "deck.html",
          receipt_path: "deck.receipt.json",
          gate_result: "pass",
          summary: "Deck ready",
        }}
      />,
    );
    const iframe = container.querySelector("iframe.result-slide");
    expect(iframe).toBeTruthy();
    expect(iframe?.getAttribute("sandbox")).toBe("");
    expect(iframe?.getAttribute("referrerpolicy")).toBe("no-referrer");
  });

  it("enforces a non-null CSP with media-src in src-tauri/tauri.conf.json", () => {
    const confPath = path.resolve(__dirname, "..", "src-tauri", "tauri.conf.json");
    const conf = JSON.parse(readFileSync(confPath, "utf8"));
    const csp = conf?.app?.security?.csp;
    expect(typeof csp).toBe("string");
    expect(csp.length).toBeGreaterThan(20);
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("http://127.0.0.1:*");
    expect(csp).toContain("media-src 'self' http://127.0.0.1:* http://localhost:* blob: data:");
  });
});

describe("Stage 2 optional-login welcome UX & cloud gate", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("en");
  });

  it("offers skip-local CTA and live EN/ZH language toggle on LoginWall / WorkWelcome", async () => {
    const onSkipLocal = vi.fn();
    render(
      <LoginWall
        onEntered={vi.fn()}
        onSkipLocal={onSkipLocal}
        cloudSignInEnabled={true}
      />,
    );

    expect(screen.getByTestId("welcome-account-note")).toBeTruthy();
    const skipBtn = screen.getByTestId("auth-entry-skip-local");
    expect(skipBtn.textContent).toContain("Continue locally without signing in");
    fireEvent.click(skipBtn);
    expect(onSkipLocal).toHaveBeenCalledTimes(1);

    // Flip language to Chinese right from the welcome screen
    const toggle = screen.getByTestId("welcome-lang-toggle");
    fireEvent.click(toggle);
    await waitFor(() => {
      expect(screen.getByTestId("auth-entry-skip-local").textContent).toContain("暂不登录");
    });
  });

  it("makes zero /v1/wall/resolve-region or refresh calls on Welcome mount when cloudSignInEnabled is false (Zero Cloud Heartbeat / Free-Tier Guard)", async () => {
    const regionSpy = vi.spyOn(wallAuth, "resolveAuthRegion").mockResolvedValue({
      region: "overseas",
      source: "fallback",
      country: null,
    });
    const refreshSpy = vi.spyOn(api, "wallRefresh").mockResolvedValue(null);
    const statusSpy = vi.spyOn(api, "wallStatus").mockResolvedValue(null);

    render(
      <LoginWall
        onEntered={vi.fn()}
        onSkipLocal={vi.fn()}
        cloudSignInEnabled={false}
      />,
    );

    await waitFor(() => expect(statusSpy).toHaveBeenCalled());
    expect(regionSpy).not.toHaveBeenCalled();
    expect(refreshSpy).not.toHaveBeenCalled();
  });

  it("defers resolveAuthRegion until user actively opens the auth dialog when cloudSignInEnabled is true", async () => {
    const regionSpy = vi.spyOn(wallAuth, "resolveAuthRegion").mockResolvedValue({
      region: "overseas",
      source: "fallback",
      country: null,
    });
    vi.spyOn(api, "wallStatus").mockResolvedValue(null);
    vi.spyOn(api, "wallRefresh").mockResolvedValue(null);

    render(
      <LoginWall
        onEntered={vi.fn()}
        onSkipLocal={vi.fn()}
        cloudSignInEnabled={true}
      />,
    );

    // While only WorkWelcome is visible, zero region probes fire
    expect(screen.getByTestId("auth-entry-login")).toBeTruthy();
    expect(regionSpy).not.toHaveBeenCalled();

    // Once user actively opens the sign-in modal, region resolution starts
    fireEvent.click(screen.getByTestId("auth-entry-login"));
    await waitFor(() => expect(regionSpy).toHaveBeenCalledTimes(1));
  });

  it("disables cloud sign-in actions and promotes local mode when cloudSignInEnabled is false", () => {
    const onSkipLocal = vi.fn();
    render(
      <LoginWall
        onEntered={vi.fn()}
        onSkipLocal={onSkipLocal}
        cloudSignInEnabled={false}
      />,
    );

    expect(screen.getByTestId("welcome-cloud-gated-note")).toBeTruthy();
    const skipBtn = screen.getByTestId("auth-entry-skip-local");
    expect(skipBtn.className).toContain("is-primary");
    const signupBtn = screen.getByTestId("auth-entry-signup") as HTMLButtonElement;
    const loginBtn = screen.getByTestId("auth-entry-login") as HTMLButtonElement;
    expect(signupBtn.disabled).toBe(true);
    expect(loginBtn.disabled).toBe(true);
  });

  it("shows honest preview notice in AccountSection when cloud_signin_enabled is false", async () => {
    vi.spyOn(api, "wallStatus").mockResolvedValue({
      enabled: false,
      auth_mode: "optional",
      wall_required: false,
      auth_available: true,
      cloud_signin_enabled: false,
      local_mode: true,
      signed_in: false,
      region: "overseas",
      email: "",
      user_id: "",
      access_expires_at: 0,
      access_expired: false,
      offline: false,
    });
    render(<AccountSection />);
    expect(await screen.findByTestId("account-cloud-gated")).toBeTruthy();
  });

  it("shows AIKDNA ID sign-in guidance without an unsigned fallback in the account edition", async () => {
    vi.spyOn(api, "wallStatus").mockResolvedValue({
      enabled: false,
      auth_mode: "optional",
      wall_required: false,
      auth_available: true,
      cloud_signin_enabled: true,
      local_mode: true,
      signed_in: false,
      region: "overseas",
      email: "",
      user_id: "",
      access_expires_at: 0,
      access_expired: false,
      offline: false,
    });
    const onOpenAccount = vi.fn();
    const snapshot: MobileDevicesSnapshot = {
      ok: true,
      devices: [],
      pending_pairings: [],
      relay: { configured: true, relay_state: "offline", queued: 0 },
      edge: { edge_mode: "sealed", ring: { identity_fingerprint: "SHA256:abc123" } },
    };
    const mockApi: MobilePairingApi = {
      getSnapshot: vi.fn(async () => snapshot),
      requestRelayCode: vi.fn(async () => ({
        ok: false,
        origin: "relay" as const,
        error_code: "sign_in_required_for_relay",
        error: "Sign in required",
      })),
      requestLocalCode: vi.fn(async () => ({
        ok: true,
        origin: "local" as const,
        pairing_id: "pair-lan-1",
        code: "123456",
        expires_in: 300,
      })),
      connectRelay: vi.fn(async () => ({
        ok: false,
        code: "sign_in_required_for_relay",
        error: "Sign in required",
      })),
      decidePairing: vi.fn(async () => ({ ok: true })),
      revokeDevice: vi.fn(async () => ({ ok: true })),
    };

    const { container } = render(
      <MobilePairingPanel api={mockApi} onOpenAccountSettings={onOpenAccount} />,
    );
    expect(await screen.findByTestId("mobile-relay-signin-card")).toBeTruthy();
    fireEvent.click(screen.getByTestId("mobile-relay-signin-btn"));
    expect(onOpenAccount).toHaveBeenCalledTimes(1);

    expect(screen.queryByTestId("mobile-generate-code-btn")).toBeNull();
    expect(screen.queryByTestId("mobile-pairing-code")).toBeNull();
    expect(mockApi.requestRelayCode).not.toHaveBeenCalled();
    expect(mockApi.requestLocalCode).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(container.textContent || "").not.toContain("已连接");
  });
});

describe("Stage 2 global EN/ZH locale detection & tray sync", () => {
  it("auto-detects zh* OS locales as zh and non-zh locales as en when no saved preference exists", () => {
    const langSpy = vi.spyOn(window.navigator, "languages", "get");
    langSpy.mockReturnValue(["zh-CN", "en-US"]);
    expect(detectSystemLanguage()).toBe("zh");
    expect(getLanguage()).toBe("zh");

    langSpy.mockReturnValue(["en-US"]);
    expect(detectSystemLanguage()).toBe("en");
    expect(getLanguage()).toBe("en");

    langSpy.mockReturnValue(["fr-FR"]);
    expect(detectSystemLanguage()).toBe("en");
    expect(getLanguage()).toBe("en");
  });

  it("respects saved kdna-work-language preference and syncs native Tauri tray language", () => {
    const invoke = vi.fn(async () => null);
    (globalThis as Record<string, unknown>).__TAURI__ = { core: { invoke } };

    setLanguage("zh");
    expect(localStorage.getItem("kdna-work-language")).toBe("zh");
    expect(getLanguage()).toBe("zh");
    expect(invoke).toHaveBeenCalledWith("set_tray_language", { lang: "zh" });

    setLanguage("en");
    expect(localStorage.getItem("kdna-work-language")).toBe("en");
    expect(getLanguage()).toBe("en");
    expect(invoke).toHaveBeenCalledWith("set_tray_language", { lang: "en" });
  });

  it("falls back to legacy openwork-language storage key on read", () => {
    localStorage.setItem("openwork-language", "zh");
    expect(getLanguage()).toBe("zh");
  });
});

describe("Phase C OSS asset hygiene, capabilities client, and legacy string purge", () => {
  it("deletes unused 40.4 MB visual review gallery.html files", () => {
    expect(existsSync(path.resolve(__dirname, "assets/visual-system/gallery.html"))).toBe(false);
    expect(existsSync(path.resolve(__dirname, "assets/illustrations/line/gallery.html"))).toBe(false);
  });

  it("getCapabilities() reads /v1/capabilities and hides phone pairing on 404", async () => {
    const fetchSpy = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          distribution: "self-hosted",
          cloud_identity: { enabled: false },
          companion_edge: {
            state: "ready",
            show_sidebar_entry: true,
            show_assistant_phone_tab: true,
            edge_mode: "sealed",
            notice: null,
          },
        }),
      } as Response)
      .mockResolvedValueOnce({
        ok: false,
        status: 404,
        json: async () => ({ detail: "Not Found" }),
      } as Response);
    vi.stubGlobal("fetch", fetchSpy);
    try {
      const ready = await api.getCapabilities();
      expect(ready.distribution).toBe("self-hosted");
      expect(ready.cloud_identity.enabled).toBe(false);
      expect(ready.companion_edge.state).toBe("ready");
      expect(ready.companion_edge.show_sidebar_entry).toBe(true);

      const fallback = await api.getCapabilities();
      expect(fallback).toEqual(api.DEFAULT_PRODUCT_CAPABILITIES);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("purges OpenWorker, aikdna iOS (Private Beta), and hardcoded account.aikdna.* commercial domains from GUI runtime sources", () => {
    const walk = (dir: string): string[] => {
      const out: string[] = [];
      for (const entry of readdirSync(dir)) {
        const full = path.join(dir, entry);
        const st = statSync(full);
        if (st.isDirectory()) {
          if (entry === "assets" || entry === "ui-states" || entry === "kdna-reader-core") continue;
          out.push(...walk(full));
        } else if (/\.(ts|tsx)$/.test(entry) && !/\.(test|spec|d)\.tsx?$/.test(entry)) {
          out.push(full);
        }
      }
      return out;
    };

    const hits: string[] = [];
    for (const file of walk(__dirname)) {
      const rel = path.relative(__dirname, file);
      const src = readFileSync(file, "utf8");
      if (rel !== "components/kdna-ui.ts" && /OpenWorker/.test(src)) {
        hits.push(`${rel}: OpenWorker`);
      }
      if (/aikdna iOS|Private Beta|内测/.test(src)) {
        hits.push(`${rel}: legacy Private Beta / 内测 string`);
      }
      if (/https:\/\/account\.aikdna\.(cn|com)/.test(src)) {
        hits.push(`${rel}: hardcoded commercial account domain`);
      }
    }
    expect(hits).toEqual([]);
  });
});
