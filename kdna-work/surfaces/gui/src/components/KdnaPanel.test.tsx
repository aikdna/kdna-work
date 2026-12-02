import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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


it("defers sample work while hidden and acknowledges an explicit request without authorizing", async () => {
  const calls = stubFetch();
  const handled = vi.fn();
  const view = render(<KdnaPanel active={false} openSampleKey={1} onSampleHandled={handled} />);
  expect(calls).not.toHaveBeenCalled();
  view.rerender(<KdnaPanel active openSampleKey={1} onSampleHandled={handled} />);
  await screen.findByText("确认并激活");
  expect(handled).toHaveBeenCalledTimes(1);
  view.rerender(<KdnaPanel active={false} openSampleKey={0} onSampleHandled={handled} />);
  view.rerender(<KdnaPanel active openSampleKey={0} onSampleHandled={handled} />);
  await waitFor(() => expect(screen.queryByText("确认并激活")).toBeNull());
  expect(calls.mock.calls.filter(([url]) => String(url).endsWith("/sample/install"))).toHaveLength(1);
  expect(calls.mock.calls.filter(([url]) => String(url).endsWith("/activate"))).toHaveLength(0);
});

it("defers an explicit browse request while hidden and opens retained management without loading or authorizing", async () => {
  const calls = stubFetch(true);
  const view = render(<KdnaPanel active={false} openBrowseKey={1} />);
  await act(async () => {});
  expect(calls).not.toHaveBeenCalled();

  view.rerender(<KdnaPanel active openBrowseKey={1} />);
  const asset = await screen.findByText("judgment.kdna");
  expect(asset.closest("[hidden]")).toBeNull();
  fireEvent.click(asset);
  const deactivate = await screen.findByRole("button", { name: "停用" });
  expect(deactivate.closest("[hidden]")).toBeNull();
  expect(calls.mock.calls.some(([url]) => /\/(?:sample\/install|inspect|validate|plan-load|load|activate|deactivate|activation\/state)$/.test(String(url)))).toBe(false);

  calls.mockClear();
  view.rerender(<KdnaPanel active={false} openBrowseKey={2} />);
  await act(async () => {});
  expect(calls).not.toHaveBeenCalled();
});

it("keeps the workspace and library default routes separate from explicit retained management", async () => {
  const calls = stubFetch(true);
  const view = render(<KdnaPanel active />);
  expect(screen.getByTestId("kdna-space").closest("[hidden]")).toBeNull();
  expect(screen.queryByText("judgment.kdna")).toBeNull();
  view.rerender(<KdnaPanel active openLibraryKey={1} />);
  await screen.findByTestId("kdna-real-library-section");
  // F1: the default management surface is the real library; the preview is an
  // explicit secondary tab and does not occupy the default page.
  expect(screen.queryByTestId("kdna-library-view")).toBeNull();
  fireEvent.click(screen.getByTestId("kdna-library-tab-preview"));
  await screen.findByTestId("kdna-library-view");
  expect(screen.getByTestId("kdna-library-view").closest("[hidden]")).toBeNull();
  expect(screen.queryByText("judgment.kdna")).toBeNull();
  // The real-assets section performs read-only listing calls. The preview
  // route must still not run the legacy inspect/plan-load/load/activation path.
  expect(
    calls.mock.calls.every(([url]) => /\/v1\/library\/(?:status|assets)(?:\?|$)/.test(String(url))),
  ).toBe(true);
});
