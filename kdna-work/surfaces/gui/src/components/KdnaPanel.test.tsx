import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { KdnaBrowseView } from "./KdnaBrowseView";
import { KdnaPanel } from "./KdnaPanel";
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

it("opens Soul KDNA Cognitive Mirror from Book #1 library card and openSoulKey", async () => {
  stubFetch(true);
  const view = render(<KdnaPanel active />);
  await screen.findByTestId("kdna-hero-soul");
  const soulTrigger =
    screen.queryByTestId("kdna-hero-soul-open") || screen.getByTestId("kdna-hero-soul-create");
  fireEvent.click(soulTrigger);
  await screen.findByTestId("soul-kdna-screen");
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
