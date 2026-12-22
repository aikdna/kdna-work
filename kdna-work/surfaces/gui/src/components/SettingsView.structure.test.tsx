import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { SettingsView } from "./SettingsView";
import i18n, { initI18n } from "../i18n";

initI18n();

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const sections = ["/v1/executor/isolation", "/v1/recovery", "/v1/growth"];
const legacyArchivePath = "/v1/recovery/legacy-archive";
const legacyArchiveStatus = {
  state: "available",
  active_path: "/fixture/current",
  legacy_path: "/fixture/previous",
  legacy_files: { path: "/fixture/files", available: true },
  local_assets: { path: "/fixture/library", available: false },
};
const response = (body: unknown = {}) => ({ ok: true, json: async () => body }) as Response;
const settingsResponse = (url: string) => response(
  String(url).endsWith(legacyArchivePath) ? legacyArchiveStatus : {},
);

function pageTitle(container: HTMLElement, label: string) {
  expect(container.querySelectorAll(".page-title-slot .page-title")).toHaveLength(1);
  expect(container.querySelector(".page-title-slot .page-title")?.textContent).toBe(label);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
}

describe("Settings owns one page title", () => {
  it("keeps the account entry discoverable without a hidden local flag", async () => {
    localStorage.removeItem("ocw.flag.account");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => settingsResponse(url)));
    render(<SettingsView />);
    expect(screen.getByTestId("settings-tab-account")).toBeTruthy();
  });
  it("keeps one title through loading, loaded sections, tab changes and the return action", async () => {
    let resolveSections!: () => void;
    const gate = new Promise<void>(resolve => { resolveSections = resolve; });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (sections.some(path => String(url).endsWith(path))) await gate;
      return settingsResponse(url);
    }));
    const onReturn = vi.fn();
    const { container } = render(<SettingsView returnAction={{ label: "返回助手", onReturn }} />);
    pageTitle(container, i18n.t("shell.settingsGeneral"));
    resolveSections();
    await screen.findByRole("heading", { level: 2, name: i18n.t("settings.growthTitle") });
    for (const key of ["settings.isolationTitle", "settings.recoveryTitle", "settings.growthTitle"]) {
      expect(screen.getByRole("heading", { level: 2, name: i18n.t(key) }).closest(".page-scroll")).toBeTruthy();
    }
    pageTitle(container, i18n.t("shell.settingsGeneral"));
    fireEvent.click(screen.getByTestId("settings-tab-voice"));
    pageTitle(container, i18n.t("shell.settingsVoice"));
    fireEvent.click(screen.getByTestId("settings-tab-appearance"));
    await screen.findByRole("heading", { level: 2, name: i18n.t("settings.growthTitle") });
    pageTitle(container, i18n.t("shell.settingsGeneral"));
    fireEvent.click(screen.getByRole("button", { name: "返回助手" }));
    expect(onReturn).toHaveBeenCalledOnce();
  });

  it("read failures and their retries never replace the page title with section titles", async () => {
    let fail = true;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (fail && sections.some(path => String(url).endsWith(path))) throw new Error("synthetic read failure");
      return settingsResponse(url);
    }));
    const { container } = render(<SettingsView />);
    await waitFor(() => expect(screen.getAllByRole("button", { name: i18n.t("common.retry") })).toHaveLength(3));
    pageTitle(container, i18n.t("shell.settingsGeneral"));
    fail = false;
    for (const retry of screen.getAllByRole("button", { name: i18n.t("common.retry") })) fireEvent.click(retry);
    await screen.findByRole("heading", { level: 2, name: i18n.t("settings.growthTitle") });
    pageTitle(container, i18n.t("shell.settingsGeneral"));
  });

  it.each([{}, { ...legacyArchiveStatus, local_assets: { path: "/fixture/library" } }])(
    "keeps Settings open and retries a malformed legacy archive response (%#)", async (malformed) => {
      let archive = malformed;
      vi.stubGlobal("fetch", vi.fn(async (url: string) => (
        String(url).endsWith(legacyArchivePath) ? response(archive) : settingsResponse(url)
      )));
      const { container } = render(<SettingsView />);
      expect(await screen.findByText("无法检查旧版档案。")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "打开旧版档案" })).toBeNull();
      pageTitle(container, i18n.t("shell.settingsGeneral"));

      archive = legacyArchiveStatus;
      fireEvent.click(screen.getByRole("button", { name: i18n.t("common.retry") }));
      expect(await screen.findByRole("button", { name: "打开旧版档案" })).toBeTruthy();
      expect(screen.getByText("/fixture/previous")).toBeTruthy();
      pageTitle(container, i18n.t("shell.settingsGeneral"));
    },
  );

  it("renders Channels tab cleanly with retired Contract B pairing absent and a single h1", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      if (u.includes("/v1/channels")) return response({ ok: true, channels: [], unsupported: [] });
      return response({});
    }));

    const { container } = render(<SettingsView initialTab="channels" companionEdge={{
      state: "developer_only", show_sidebar_entry: false, show_assistant_phone_tab: false, edge_mode: "sealed",
    }} />);
    pageTitle(container, i18n.t("shell.settingsChannels"));
    expect(screen.getByTestId("companion-edge-retired-card")).toBeTruthy();
    expect(screen.queryByTestId("mobile-pairing-panel")).toBeNull();
    expect(screen.queryByTestId("companion-edge-dev-disclosure")).toBeNull();
    expect(screen.queryByTestId("desktop-edge-plain-notice")).toBeNull();

    cleanup();
    const disabledView = render(
      <SettingsView
        initialTab="channels"
        companionEdge={{
          state: "disabled",
          show_sidebar_entry: false,
          show_assistant_phone_tab: false,
          edge_mode: "sealed",
          notice: null,
        }}
      />,
    );
    pageTitle(disabledView.container, i18n.t("shell.settingsChannels"));
    expect(screen.queryByTestId("settings-connect-phone")).toBeNull();
    expect(screen.queryByTestId("mobile-pairing-panel")).toBeNull();
  });
});
