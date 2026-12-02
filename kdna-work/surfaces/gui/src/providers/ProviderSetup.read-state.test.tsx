import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ProviderCards, ProviderForm, useProviderSetup } from "./ProviderSetup";
import { initI18n } from "../i18n";
const api = vi.hoisted(() => ({ getProviders: vi.fn(), setProvider: vi.fn(), verifyProvider: vi.fn(), removeProvider: vi.fn() }));
vi.mock("../api", async original => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n();
const provider = { name: "synthetic", title: "Synthetic provider", configured: false, needs_key: true, values: {}, suggested_models: [], recommended_model: null,
  fields: [{ key: "api_key", label: "API key", secret: true, required: true, help: "", placeholder: "Synthetic key" }] };
function Harness() { const ps = useProviderSetup(); return <><button onClick={ps.refreshProviders}>Refresh list</button>{ps.sel === null ? <ProviderCards ps={ps} tp="probe" /> : <ProviderForm ps={ps} tp="probe" />}</>; }
beforeEach(() => { vi.resetAllMocks(); api.getProviders.mockResolvedValue([provider]); });
afterEach(cleanup);
it("does not crash or fabricate empty state on a non-array response, and retries in place", async () => {
  api.getProviders.mockResolvedValueOnce({ error: "synthetic error JSON" });
  render(<Harness />);
  await screen.findByTestId("probe-providers-error");
  expect(screen.queryByTestId("probe-providers-empty")).toBeNull();
  fireEvent.click(screen.getByTestId("probe-providers-error-retry"));
  await screen.findByTestId("probe-provider-synthetic");
  expect(api.verifyProvider).not.toHaveBeenCalled();
  expect(api.setProvider).not.toHaveBeenCalled();
});
it("retains selected provider and unsaved fields through failed refresh and retry", async () => {
  render(<Harness />);
  fireEvent.click(await screen.findByTestId("probe-provider-synthetic"));
  const input = screen.getByTestId("probe-field-api_key") as HTMLInputElement;
  fireEvent.change(input, { target: { value: "synthetic-draft" } });
  api.getProviders.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(screen.getByRole("button", { name: "Refresh list" }));
  await screen.findByTestId("probe-providers-error");
  expect(input.value).toBe("synthetic-draft");
  fireEvent.click(screen.getByTestId("probe-providers-error-retry"));
  await waitFor(() => expect(screen.queryByTestId("probe-providers-error")).toBeNull());
  expect((screen.getByTestId("probe-field-api_key") as HTMLInputElement).value).toBe("synthetic-draft");
  expect(api.verifyProvider).not.toHaveBeenCalled();
  expect(api.setProvider).not.toHaveBeenCalled();
});
