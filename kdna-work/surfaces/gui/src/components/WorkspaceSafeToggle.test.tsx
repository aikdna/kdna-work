import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import {
  DEFAULT_WORKSPACE_SAFE_BOUNDARIES,
  type WorkspaceSafeProfileName,
  type WorkspaceSafeStatusResponse,
} from "../api/workspaceSafe";

vi.mock("../api/workspaceSafe", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/workspaceSafe")>();
  return {
    ...actual,
    getWorkspaceSafeStatus: vi.fn(),
    setWorkspaceSafeProfile: vi.fn(),
  };
});

import * as workspaceSafeApi from "../api/workspaceSafe";
import { WorkspaceSafeToggle } from "./WorkspaceSafeToggle";

initI18n();

function makeStatus(
  profile: WorkspaceSafeProfileName,
  overrides: Partial<WorkspaceSafeStatusResponse> = {},
): WorkspaceSafeStatusResponse {
  const isSafe = profile === "workspace_safe";
  return {
    ok: true,
    profile,
    scope: "global",
    session_id: null,
    sandbox_available: true,
    sandbox_active: isSafe,
    settings: {
      local_sandbox: isSafe,
      sandbox_auto_run: isSafe,
      sandbox_auto_write: isSafe,
      context_prune: isSafe,
    },
    invariants: {
      require_seatbelt_for_auto_shell: true,
      block_outbound_network_auto: true,
      block_outside_workspace_auto: true,
      block_destructive_delete_auto: true,
      block_credential_env_auto: true,
    },
    summary: DEFAULT_WORKSPACE_SAFE_BOUNDARIES[profile],
    ...overrides,
  };
}

describe("WorkspaceSafeToggle", () => {
  beforeEach(async () => {
    vi.resetAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
  });

  it("loads status, toggles standard -> workspace_safe, and displays exact Chinese boundary tagline", async () => {
    const getMock = vi.mocked(workspaceSafeApi.getWorkspaceSafeStatus);
    const setMock = vi.mocked(workspaceSafeApi.setWorkspaceSafeProfile);
    getMock.mockResolvedValueOnce(makeStatus("standard"));
    setMock.mockResolvedValueOnce(makeStatus("workspace_safe"));
    const onChange = vi.fn();

    render(<WorkspaceSafeToggle sessionId="s-1" onChange={onChange} />);

    const sw = (await screen.findByTestId("workspace-safe-switch")) as HTMLButtonElement;
    await waitFor(() => expect(sw.disabled).toBe(false));
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(getMock).toHaveBeenCalledWith({ sessionId: "s-1" });

    fireEvent.click(sw);

    await waitFor(() => expect(sw.getAttribute("aria-checked")).toBe("true"));
    expect(setMock).toHaveBeenCalledWith({
      profile: "workspace_safe",
      sessionId: "s-1",
      persist: undefined,
    });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("workspace-safe-tagline").textContent).toContain(
      "工作区内自动读写 · 联网/删改/工作区外仍须确认",
    );
  });

  it("expands and dismisses the boundary explanation card with allowed vs always-ask lists", async () => {
    render(<WorkspaceSafeToggle initialStatus={makeStatus("workspace_safe")} />);

    const boundsBtn = screen.getByTestId("workspace-safe-bounds-btn");
    expect(boundsBtn.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId("workspace-safe-boundary-card")).toBeNull();

    fireEvent.click(boundsBtn);
    expect(boundsBtn.getAttribute("aria-expanded")).toBe("true");
    const card = screen.getByTestId("workspace-safe-boundary-card");
    expect(card.textContent).toContain("工作区内自动放行");
    expect(card.textContent).toContain("始终强制人工审批");
    expect(screen.getByTestId("workspace-safe-allowed-list").querySelectorAll("li").length).toBeGreaterThanOrEqual(3);
    expect(screen.getByTestId("workspace-safe-approval-list").querySelectorAll("li").length).toBeGreaterThanOrEqual(4);

    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("workspace-safe-boundary-card")).toBeNull());
  });

  it("shows honest sandbox unavailable notice when Seatbelt is missing on host", () => {
    render(
      <WorkspaceSafeToggle
        initialStatus={makeStatus("workspace_safe", {
          sandbox_available: false,
          sandbox_active: false,
        })}
      />,
    );

    fireEvent.click(screen.getByTestId("workspace-safe-bounds-btn"));
    expect(screen.getByTestId("workspace-safe-sandbox-notice").textContent).toContain(
      "Seatbelt",
    );
  });

  it("renders localized English copy when i18n language is en", async () => {
    await i18n.changeLanguage("en");
    render(<WorkspaceSafeToggle initialStatus={makeStatus("workspace_safe")} />);

    expect(screen.getByTestId("workspace-safe-tagline").textContent).toContain(
      "Auto read/write in workspace",
    );
    fireEvent.click(screen.getByTestId("workspace-safe-bounds-btn"));
    const card = screen.getByTestId("workspace-safe-boundary-card");
    expect(card.textContent).toContain("Allowed automatically in workspace");
    expect(card.textContent).toContain("Always requires manual approval");
  });

  it("handles protected read-only session error without flipping switch state", async () => {
    const setMock = vi.mocked(workspaceSafeApi.setWorkspaceSafeProfile);
    setMock.mockRejectedValueOnce(new Error("assistant_project_session_read_only"));

    render(
      <WorkspaceSafeToggle
        sessionId="s-protected"
        initialStatus={makeStatus("standard")}
      />,
    );

    const sw = screen.getByTestId("workspace-safe-switch");
    fireEvent.click(sw);

    const alert = await screen.findByTestId("workspace-safe-error");
    expect(alert.textContent).toContain("受保护会话为只读状态");
    expect(sw.getAttribute("aria-checked")).toBe("false");
  });

  it("contains zero hardcoded hex color literals in TSX and CSS sources", () => {
    const cssSrc = readFileSync(resolve(__dirname, "WorkspaceSafeToggle.css"), "utf8");
    const tsxSrc = readFileSync(resolve(__dirname, "WorkspaceSafeToggle.tsx"), "utf8");
    expect(cssSrc.match(/#[0-9a-fA-F]{3,8}\b/g)).toBeNull();
    expect(tsxSrc.match(/#[0-9a-fA-F]{3,8}\b/g)).toBeNull();
  });
});
