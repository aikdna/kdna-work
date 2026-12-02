import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { FolderGate } from "./FolderGate";
import { initI18n } from "../i18n";

initI18n(); // zh default so t() resolves real strings

// First-session workspace establishment (prerequisite fix 2026-08-07): the desktop
// sidecar ships no --cwd, so on first launch the gate must let the user pick/create a
// workspace and MUST hit POST /v1/workspaces/open (the runtime setter that anchors the
// kdna ecosystem). This pins the exact request that gate → endpoint path rides on.

function stubFetch() {
  const calls: { url: string; method: string; body: any }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    const method = (init?.method || "GET").toUpperCase();
    calls.push({ url: u, method, body: JSON.parse(String(init?.body || "{}")) });
    if (u.includes("/v1/workspaces/recent")) {
      return { ok: true, json: async () => ({ workspaces: [] }) } as Response;
    }
    if (u.includes("/v1/workspaces/open")) {
      return {
        ok: true,
        json: async () => ({ ok: true, path: "/ws/my-task" }),
      } as Response;
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return { fn, calls };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("FolderGate (first-session workspace establishment)", () => {
  it("opens an existing folder through POST /v1/workspaces/open", async () => {
    const { fn, calls } = stubFetch();
    const onChoose = vi.fn();
    render(<FolderGate onChoose={onChoose} />);

    const input = screen.getByPlaceholderText("例如 /Users/你的用户名/项目");
    fireEvent.change(input, { target: { value: "/ws/my-task" } });
    fireEvent.click(screen.getByRole("button", { name: "打开" }));

    expect(fn).toHaveBeenCalled();
    const open = calls.find((c) => c.method === "POST" && c.url.includes("/v1/workspaces/open"));
    expect(open).toBeTruthy();
    expect(open!.body).toEqual({ path: "/ws/my-task", create: false });
    await waitFor(() => expect(onChoose).toHaveBeenCalledWith("/ws/my-task", undefined));
  });

  it("creates a missing folder through POST /v1/workspaces/open in create mode", async () => {
    const { calls } = stubFetch();
    const onChoose = vi.fn();
    render(<FolderGate onChoose={onChoose} create />);

    const input = screen.getByPlaceholderText("例如 /Users/你的用户名/项目");
    fireEvent.change(input, { target: { value: "/ws/brand-new" } });
    fireEvent.click(screen.getByRole("button", { name: "创建" }));

    const open = calls.find((c) => c.method === "POST" && c.url.includes("/v1/workspaces/open"));
    expect(open).toBeTruthy();
    expect(open!.body).toEqual({ path: "/ws/brand-new", create: true });
    await waitFor(() => expect(onChoose).toHaveBeenCalledWith("/ws/my-task", undefined));
  });
});
