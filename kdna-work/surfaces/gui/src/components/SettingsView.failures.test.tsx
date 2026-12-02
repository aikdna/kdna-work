import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { SettingsView } from "./SettingsView";
import i18n, { initI18n } from "../i18n";

const api = vi.hoisted(() => ({
  getSettings: vi.fn(), getTrustedWorkspaces: vi.fn(), getBrowserRun: vi.fn(),
  setMemoryEnabled: vi.fn(), setContextBar: vi.fn(), setSessionsPeek: vi.fn(),
  setPdfSettings: vi.fn(), setCompactionSettings: vi.fn(), setScratchBase: vi.fn(),
  setWorkspaceTrusted: vi.fn(), setBrowserRun: vi.fn(), clearBrowserRun: vi.fn(),
}));
vi.mock("../api", async original => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n();
const stored = {
  memory_enabled: true, context_bar: true, sessions_peek: 9, scratch_base: "/synthetic/original",
  pdf_fallback: "images", pdf_max_pages: 34, pdf_max_mb: 4,
  compaction_threshold_pct: 0.42, compaction_cap_tokens: 90000, compaction_model: "saved-model",
  models: ["saved-model"], model_labels: {},
};
beforeEach(() => {
  vi.resetAllMocks();
  api.getSettings.mockResolvedValue(stored);
  api.getTrustedWorkspaces.mockResolvedValue([]);
  api.getBrowserRun.mockResolvedValue({ has_key: false, enabled: false });
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({
    ok: true,
    // /v1/providers returns an array, unlike the unrelated status endpoints.
    json: async () => String(url).split("?")[0].endsWith("/v1/providers") ? [] : {},
  })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("keeps failed General and Memory reads unknown and retries actual stored values", async () => {
  api.getSettings.mockRejectedValue(new Error("offline"));
  api.getTrustedWorkspaces.mockRejectedValue(new Error("offline"));
  api.getBrowserRun.mockRejectedValue(new Error("offline"));
  render(<SettingsView />);
  for (const id of ["sidebar-settings-card", "context-bar-card", "files-card", "browser-run-card", "trusted-workspaces"]) {
    await screen.findByTestId(`${id}-read-error`);
  }
  expect(screen.queryByTestId("context-bar-toggle")).toBeNull();
  expect(screen.queryByText(i18n.t("shell.trustedWsEmpty"))).toBeNull();
  expect(screen.queryByText(i18n.t("shell.browserRunStatusOff"))).toBeNull();
  fireEvent.click(screen.getByTestId("settings-tab-memory"));
  await screen.findByTestId("memory-card-read-error");
  expect(screen.queryByTestId("memory-toggle")).toBeNull();
  api.getSettings.mockResolvedValue({ ...stored, memory_enabled: false });
  fireEvent.click(screen.getByTestId("memory-card-read-error-retry"));
  const toggle = await screen.findByTestId("memory-toggle") as HTMLInputElement;
  expect(toggle.checked).toBe(false);
});

it("does not invent PDF or compaction defaults after a failed read", async () => {
  api.getSettings.mockRejectedValue(new Error("offline"));
  render(<SettingsView initialTab="models" />);
  await screen.findByTestId("token-savings-card-read-error");
  await screen.findByTestId("compaction-card-read-error");
  expect(screen.queryByTestId("pdf-max-pages")).toBeNull();
  expect(screen.queryByTestId("compaction-threshold")).toBeNull();
  api.getSettings.mockResolvedValue(stored);
  fireEvent.click(screen.getByTestId("token-savings-card-read-error-retry"));
  fireEvent.click(screen.getByTestId("compaction-card-read-error-retry"));
  expect((await screen.findByTestId("pdf-max-pages") as HTMLInputElement).value).toBe("34");
  expect((await screen.findByTestId("compaction-threshold") as HTMLInputElement).value).toBe("42");
});

it.each([
  ["memory", "memory-toggle", "memory-card", "setMemoryEnabled", true, false],
  ["appearance", "context-bar-toggle", "context-bar-card", "setContextBar", true, false],
  ["appearance", "sessions-peek", "sidebar-settings-card", "setSessionsPeek", "9", "12"],
  ["models", "pdf-max-pages", "token-savings-card", "setPdfSettings", "34", "36"],
  ["models", "compaction-threshold", "compaction-card", "setCompactionSettings", "42", "50"],
] as const)("keeps the confirmed %s/%s value after a refused save and retries", async (tab, controlId, cardId, method, original, wanted) => {
  api[method].mockResolvedValueOnce({ ok: false }).mockResolvedValue({ ok: true });
  render(<SettingsView initialTab={tab} />);
  const control = await screen.findByTestId(controlId) as HTMLInputElement;
  if (typeof wanted === "boolean") fireEvent.click(control);
  else fireEvent.change(control, { target: { value: wanted } });
  await screen.findByTestId(`${cardId}-save-error`);
  expect(typeof original === "boolean" ? control.checked : control.value).toBe(original);
  fireEvent.click(screen.getByTestId(`${cardId}-save-error-retry`));
  await waitFor(() => expect(typeof wanted === "boolean" ? control.checked : control.value).toBe(wanted));
  expect(api[method]).toHaveBeenCalledTimes(2);
  expect(api[method].mock.calls[0]).toEqual(api[method].mock.calls[1]);
});

it("keeps the scratch draft on a network save failure without showing saved", async () => {
  api.setScratchBase.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ ok: true });
  render(<SettingsView />);
  const input = await screen.findByPlaceholderText("~/kdna-work") as HTMLInputElement;
  fireEvent.change(input, { target: { value: "/synthetic/draft" } });
  fireEvent.click(within(screen.getByTestId("files-card")).getByRole("button", { name: i18n.t("shell.save") }));
  await screen.findByTestId("files-card-save-error");
  expect(input.value).toBe("/synthetic/draft");
  expect(screen.queryByText(i18n.t("shell.filesSaved"))).toBeNull();
  fireEvent.click(screen.getByTestId("files-card-save-error-retry"));
  await screen.findByText(i18n.t("shell.filesSaved"));
  expect(input.value).toBe("/synthetic/draft");
});

it("does not remove trusted rows after a refused revoke", async () => {
  api.getTrustedWorkspaces.mockResolvedValue([{ workspace: "/synthetic/trusted", requested_commands: [], exists: true }]);
  api.setWorkspaceTrusted.mockResolvedValueOnce({ ok: false }).mockResolvedValue({ ok: true });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<SettingsView />);
  await screen.findByText("/synthetic/trusted");
  fireEvent.click(within(screen.getByTestId("trusted-workspaces-card")).getByRole("button", { name: i18n.t("shell.revoke") }));
  await screen.findByTestId("trusted-workspaces-save-error");
  expect(screen.getByText("/synthetic/trusted")).toBeTruthy();
  api.getTrustedWorkspaces.mockResolvedValue([]);
  fireEvent.click(screen.getByTestId("trusted-workspaces-save-error-retry"));
  await waitFor(() => expect(screen.queryByText("/synthetic/trusted")).toBeNull());
});

it("retains browser configuration and drafts after a failed clear", async () => {
  api.getBrowserRun.mockResolvedValue({ has_key: true, enabled: true });
  api.clearBrowserRun.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ ok: true });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<SettingsView />);
  const input = await screen.findByPlaceholderText(i18n.t("shell.browserRunAccount")) as HTMLInputElement;
  fireEvent.change(input, { target: { value: "synthetic-account-draft" } });
  fireEvent.click(screen.getByRole("button", { name: i18n.t("shell.browserRunClear") }));
  await screen.findByTestId("browser-run-card-save-error");
  expect(input.value).toBe("synthetic-account-draft");
  expect(screen.getByText(i18n.t("shell.browserRunStatusOn"))).toBeTruthy();
  api.getBrowserRun.mockResolvedValue({ has_key: false, enabled: false });
  fireEvent.click(screen.getByTestId("browser-run-card-save-error-retry"));
  await screen.findByText(i18n.t("shell.browserRunStatusOff"));
  expect(input.value).toBe("");
});

it("discards the failed scratch operation when the user writes a newer draft", async () => {
  api.setScratchBase.mockResolvedValueOnce({ ok: false }).mockResolvedValue({ ok: true });
  render(<SettingsView />);
  const input = await screen.findByPlaceholderText("~/kdna-work") as HTMLInputElement;
  const save = within(screen.getByTestId("files-card")).getByRole("button", { name: i18n.t("shell.save") });
  fireEvent.change(input, { target: { value: "/synthetic/first-draft" } });
  fireEvent.click(save);
  await screen.findByTestId("files-card-save-error");
  fireEvent.change(input, { target: { value: "/synthetic/new-draft" } });
  expect(screen.queryByTestId("files-card-save-error-retry")).toBeNull();
  fireEvent.click(save);
  await screen.findByText(i18n.t("shell.filesSaved"));
  expect(api.setScratchBase.mock.calls).toEqual([["/synthetic/first-draft"], ["/synthetic/new-draft"]]);
  expect(input.value).toBe("/synthetic/new-draft");
});

it("discards a failed browser operation when either credential draft changes", async () => {
  api.setBrowserRun.mockResolvedValueOnce({ ok: false }).mockResolvedValue({ ok: true });
  render(<SettingsView />);
  const account = await screen.findByPlaceholderText(i18n.t("shell.browserRunAccount")) as HTMLInputElement;
  const token = screen.getByPlaceholderText(i18n.t("shell.browserRunToken")) as HTMLInputElement;
  fireEvent.change(account, { target: { value: "first-synthetic-account" } });
  fireEvent.click(within(screen.getByTestId("browser-run-card")).getByRole("button", { name: i18n.t("shell.browserRunSave") }));
  await screen.findByTestId("browser-run-card-save-error");
  fireEvent.change(account, { target: { value: "new-synthetic-account" } });
  fireEvent.change(token, { target: { value: "synthetic-not-a-real-secret" } });
  expect(screen.queryByTestId("browser-run-card-save-error-retry")).toBeNull();
  fireEvent.click(within(screen.getByTestId("browser-run-card")).getByRole("button", { name: i18n.t("shell.browserRunSave") }));
  await screen.findByText(i18n.t("shell.browserRunSaved"));
  expect(api.setBrowserRun).toHaveBeenLastCalledWith({ api_key: "synthetic-not-a-real-secret", account_id: "new-synthetic-account", enabled: true });
});
