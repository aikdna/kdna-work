import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { KdnaBrowseView } from "./KdnaBrowseView";
import { initI18n } from "../i18n";

initI18n(); // zh default so t() resolves real strings

// KdnaBrowseView remains the explicit legacy integration surface. Its
// loading / empty / error states are the three-piece AsyncState contract —
// never a fake empty: a failed first fetch shows an honest error with retry.

const noop = () => {};

function stubFetch(assets: any[], fail = false) {
  const fn = vi.fn(async (url: string) => {
    const u = String(url);
    if (fail) throw new Error("backend down");
    if (u.includes("/v1/kdna/status")) {
      return { ok: true, json: async () => ({ workspace: "/ws", cli: { kdna: { available: true, command: ["kdna"] } } }) } as Response;
    }
    if (u.includes("/v1/kdna/assets")) {
      return { ok: true, json: async () => ({ assets }) } as Response;
    }
    if (u.includes("/v1/kdna/activation")) {
      return { ok: true, json: async () => ({ workspace: "/ws", active: null, active_record: null, assets: [], backend: { available: true, version: "0.6.0" } }) } as Response;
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

describe("KdnaBrowseView three-piece state", () => {
  it("renders the empty welcome when there are no assets", async () => {
    stubFetch([]);
    render(<KdnaBrowseView onOpenCreate={noop} onOpenLibrary={noop} onOpenMcp={noop} onOpenLineage={noop} onSelect={noop} />);
    await waitFor(() => {
      expect(screen.getByTestId("kdna-empty")).toBeTruthy();
    });
  });

  it("renders an honest error with retry on a failed first fetch, never a fake empty", async () => {
    stubFetch([], true);
    render(<KdnaBrowseView onOpenCreate={noop} onOpenLibrary={noop} onOpenMcp={noop} onOpenLineage={noop} onSelect={noop} />);
    await waitFor(() => {
      expect(screen.getByTestId("kdna-collection-error")).toBeTruthy();
    });
  });

  it("retry re-runs the loader and lands on real data", async () => {
    const fn = stubFetch([], true);
    render(<KdnaBrowseView onOpenCreate={noop} onOpenLibrary={noop} onOpenMcp={noop} onOpenLineage={noop} onSelect={noop} />);
    await waitFor(() => expect(screen.getByTestId("kdna-collection-error")).toBeTruthy());

    fn.mockImplementation(async (url: string) => {
      const u = String(url);
      if (u.includes("/v1/kdna/status")) {
        return { ok: true, json: async () => ({ workspace: "/ws", cli: { kdna: { available: true, command: ["kdna"] } } }) } as Response;
      }
      if (u.includes("/v1/kdna/assets")) {
        return { ok: true, json: async () => ({ assets: [{ path: "/ws/a.kdna", name: "a.kdna", relative: "a.kdna", size_bytes: 12 }] }) } as Response;
      }
      if (u.includes("/v1/kdna/activation")) {
        return { ok: true, json: async () => ({ workspace: "/ws", active: null, active_record: null, assets: [], backend: { available: true, version: "0.6.0" } }) } as Response;
      }
      return { ok: true, json: async () => ({}) } as Response;
    });
    fireEvent.click(screen.getByTestId("kdna-collection-error-retry"));
    await waitFor(() => {
      expect(screen.getAllByText("a.kdna").length).toBeGreaterThan(0);
    });
    expect(screen.queryByTestId("kdna-collection-error")).toBeNull();
  });
  // R3: the check-result badge was the literal English "OK"/"FAIL" while the line right next to it
  // (actionLabel) already rode i18n. zh is the product's primary voice, so the badge says 通过/未通过.
  it("R3: the check result badge speaks Chinese, never OK/FAIL", async () => {
    const base = stubFetch([{ path: "/ws/a.kdna", name: "a.kdna", relative: "a.kdna", size_bytes: 12 }]);
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).includes("/v1/kdna/inspect")) {
        return { ok: true, json: async () => ({ ok: false, action: "inspect", output: "" }) } as Response;
      }
      return (base as any)(url, init);
    }));
    render(<KdnaBrowseView onOpenCreate={noop} onOpenLibrary={noop} onOpenMcp={noop} onOpenLineage={noop} onSelect={noop} />);
    fireEvent.click(await screen.findByTestId("kdna-asset-row"));
    fireEvent.click(await screen.findByTitle("\u67e5\u770b"));
    await waitFor(() => expect(screen.getByText("\u672a\u901a\u8fc7")).toBeTruthy());
    expect(screen.queryByText("FAIL")).toBeNull();
  });

});
