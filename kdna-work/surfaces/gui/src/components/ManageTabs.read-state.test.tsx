import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ListeningSessionsBlock, McpTab, ModelsTab } from "./ManageTabs";
import i18n, { initI18n } from "../i18n";
const api = vi.hoisted(() => ({ getSettings: vi.fn(), getProviders: vi.fn(), getMcpServers: vi.fn(), getSubscriptions: vi.fn(), reloadMcp: vi.fn(), unsubscribeChannel: vi.fn(), addMcpServer: vi.fn() }));
vi.mock("../api", async original => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n();
beforeEach(() => { vi.resetAllMocks(); api.getSettings.mockResolvedValue({ models: [], model_labels: {} }); api.getProviders.mockResolvedValue([]); api.getMcpServers.mockResolvedValue([]); api.getSubscriptions.mockResolvedValue([]); api.reloadMcp.mockResolvedValue({ ok: true }); });
afterEach(cleanup);
it("names HTTP sign-in selection and leaves its gated OAuth submission unchanged", async () => {
  api.addMcpServer.mockResolvedValue({ ok: false, error: "Synthetic refusal" });
  render(<McpTab/>);
  fireEvent.click(await screen.findByRole("button", { name: i18n.t("conn.mcpAddOne") }));
  fireEvent.click(screen.getByTestId("mcp-add-transport-http"));
  const auth = screen.getByRole("combobox", { name: i18n.t("conn.signIn") });
  fireEvent.change(auth, { target: { value: "oauth" } });
  fireEvent.change(screen.getByTestId("mcp-add-name"), { target: { value: "synthetic-http" } });
  fireEvent.change(screen.getByTestId("mcp-add-url"), { target: { value: "https://example.invalid/mcp" } });
  fireEvent.click(screen.getByTestId("mcp-add-save"));
  await screen.findByText("Synthetic refusal");
  expect(api.addMcpServer).toHaveBeenCalledTimes(1);
  expect(api.addMcpServer).toHaveBeenCalledWith("synthetic-http", {
    enabled: true, trust: "gated", requires_approval: true, type: "http", url: "https://example.invalid/mcp", auth: "oauth",
  });
  expect((auth as HTMLSelectElement).value).toBe("oauth");
});
it("shows settings failure instead of loading forever and retries without remounting", async () => {
  api.getSettings.mockRejectedValueOnce(new Error("offline"));
  render(<ModelsTab />);
  await screen.findByTestId("models-settings-error");
  expect(screen.queryByTestId("models-settings-loading")).toBeNull();
  fireEvent.click(screen.getByTestId("models-settings-error-retry"));
  await waitFor(() => expect(screen.queryByTestId("models-settings-error")).toBeNull());
  expect(api.getSettings).toHaveBeenCalledTimes(2);
});
it("does not show no MCP servers after a failed read and can recover a known row", async () => {
  api.getMcpServers.mockRejectedValueOnce(new Error("offline")).mockResolvedValue([{ name: "synthetic-mcp", enabled: false, status: "disconnected", transport: "stdio", auth: "none", trust: "gated" }]);
  render(<McpTab />);
  await screen.findByTestId("mcp-read-error");
  expect(screen.queryByText(i18n.t("conn.mcpEmpty"))).toBeNull();
  fireEvent.click(screen.getByTestId("mcp-read-error-retry"));
  await screen.findByText("synthetic-mcp");
  api.getMcpServers.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("conn.reloadNow") }));
  await screen.findByTestId("mcp-read-error");
  expect(screen.getByText("synthetic-mcp")).toBeTruthy();
});
it("does not label an unread subscription list as zero, and offers retry", async () => {
  api.getSubscriptions.mockRejectedValueOnce(new Error("offline"));
  render(<ListeningSessionsBlock c={{ name: "slack", title: "Synthetic Slack" } as any} />);
  await screen.findByTestId("listening-slack-error");
  expect(screen.queryByText(i18n.t("conn.listeningEmpty"))).toBeNull();
  expect(screen.queryByText(i18n.t("conn.listeningTitle", { title: "Synthetic Slack", count: 0 }))).toBeNull();
  fireEvent.click(screen.getByTestId("listening-slack-error-retry"));
  await screen.findByText(i18n.t("conn.listeningEmpty"));
});
