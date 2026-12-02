import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { InboxConfigure } from "./InboxConfigure";
import i18n, { initI18n } from "../i18n";
import { INBOX_CHANGED } from "../api";

const api = vi.hoisted(() => ({
  getConnectors: vi.fn(), getDmRoute: vi.fn(), getInboxRouting: vi.fn(),
  getRecentChannels: vi.fn(), getSessions: vi.fn(), getSubscriptions: vi.fn(),
  getUnrouted: vi.fn(), setInboxBinding: vi.fn(),
}));
vi.mock("../api", async original => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n();
const reads = [api.getConnectors, api.getDmRoute, api.getInboxRouting, api.getRecentChannels,
  api.getSessions, api.getSubscriptions, api.getUnrouted];
const sections = ["mirror", "dm", "subscriptions", "unrouted"];
function emptyReads() {
  api.getConnectors.mockResolvedValue([]);
  api.getDmRoute.mockResolvedValue(null);
  api.getInboxRouting.mockResolvedValue([]);
  api.getRecentChannels.mockResolvedValue([]);
  api.getSessions.mockResolvedValue([]);
  api.getSubscriptions.mockResolvedValue([]);
  api.getUnrouted.mockResolvedValue([]);
}
function expectNoInventedEmpty() {
  expect(screen.queryByText(i18n.t("inbox.cfgInAppOnly"))).toBeNull();
  expect(screen.queryByRole("option", { name: i18n.t("inbox.cfgDmNone") })).toBeNull();
  expect(screen.queryByText(i18n.t("inbox.cfgSubsEmpty"))).toBeNull();
  expect(screen.queryByText(i18n.t("inbox.cfgUnroutedEmpty"))).toBeNull();
}
beforeEach(() => { vi.resetAllMocks(); emptyReads(); });
afterEach(cleanup);

it("distinguishes unread routing, DM, subscriptions and unrouted lists from confirmed empty", () => {
  for (const read of reads) read.mockReturnValue(new Promise(() => {}));
  render(<InboxConfigure />);
  for (const section of sections) expect(screen.getByTestId(`inbox-${section}-read-loading`)).toBeTruthy();
  expectNoInventedEmpty();
});

it("shows a retry for each failed section and only shows empty after a successful read", async () => {
  for (const read of reads) read.mockRejectedValue(new Error("offline"));
  render(<InboxConfigure />);
  for (const section of sections) await screen.findByTestId(`inbox-${section}-read-error`);
  expectNoInventedEmpty();
  emptyReads();
  for (const section of sections) fireEvent.click(screen.getByTestId(`inbox-${section}-read-error-retry`));
  await screen.findByText(i18n.t("inbox.cfgSubsEmpty"));
  await screen.findByText(i18n.t("inbox.cfgUnroutedEmpty"));
  await screen.findByText(i18n.t("inbox.cfgInAppOnly"));
  expect(screen.getByRole("option", { name: i18n.t("inbox.cfgDmNone") })).toBeTruthy();
  for (const section of sections) expect(screen.queryByTestId(`inbox-${section}-read-error`)).toBeNull();
});

it("keeps confirmed rows, routing and edit drafts after an event refresh fails", async () => {
  api.getConnectors.mockResolvedValue([{ name: "slack", approval_owner_ids: ["owner"] }]);
  api.getDmRoute.mockResolvedValue("known-session");
  api.getInboxRouting.mockResolvedValue([{ name: "default", channel: "slack", target: "C-known" }]);
  api.getRecentChannels.mockResolvedValue([{ channel: "slack:C-known", name: "known-room" }]);
  api.getSessions.mockResolvedValue([{ session_id: "known-session", title: "Known session" }]);
  api.getSubscriptions.mockResolvedValue([{ session_id: "known-session", session_title: "Known subscription", channel: "slack:C-subs", routing_target: "slack:C-known" }]);
  api.getUnrouted.mockResolvedValue([{ source: "Known source", sender: "synthetic", text: "Known message", reason: "delivery-failed", ts: 1 }]);
  render(<InboxConfigure />);
  await screen.findByText("Known message");
  const mirror = within(screen.getByTestId("inbox-mirror-card"));
  const subscriptions = within(screen.getByTestId("inbox-subscriptions-card"));
  const mirrorInput = mirror.getByRole("textbox") as HTMLInputElement;
  const channelInput = subscriptions.getByRole("textbox") as HTMLInputElement;
  const sessionSelect = subscriptions.getByRole("combobox") as HTMLSelectElement;
  fireEvent.change(mirrorInput, { target: { value: "slack:C-draft" } });
  fireEvent.change(channelInput, { target: { value: "slack:C-new" } });
  fireEvent.change(sessionSelect, { target: { value: "known-session" } });
  for (const read of reads) read.mockRejectedValue(new Error("offline"));
  act(() => { window.dispatchEvent(new Event(INBOX_CHANGED)); });
  for (const section of sections) await screen.findByTestId(`inbox-${section}-read-error`);
  expect(mirror.getByText("#known-room")).toBeTruthy();
  expect(screen.getByText("Known subscription")).toBeTruthy();
  expect(screen.getByText("Known message")).toBeTruthy();
  expect((within(screen.getByTestId("inbox-dm-card")).getByRole("combobox") as HTMLSelectElement).value).toBe("known-session");
  expect(mirrorInput.value).toBe("slack:C-draft");
  expect(channelInput.value).toBe("slack:C-new");
  expect(sessionSelect.value).toBe("known-session");
  expect(mirror.queryByText(i18n.t("inbox.cfgOwnerWarn"))).toBeNull();
  expect((mirror.getByRole("button", { name: i18n.t("inbox.cfgSet") }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.keyDown(mirrorInput, { key: "Enter" });
  expect(api.setInboxBinding).not.toHaveBeenCalled();
  api.getConnectors.mockResolvedValue([{ name: "slack", approval_owner_ids: ["owner"] }]);
  api.getInboxRouting.mockResolvedValue([{ name: "default", channel: "slack", target: "C-known" }]);
  api.getRecentChannels.mockResolvedValue([{ channel: "slack:C-known", name: "known-room" }]);
  fireEvent.click(screen.getByTestId("inbox-mirror-read-error-retry"));
  await waitFor(() => expect(screen.queryByTestId("inbox-mirror-read-error")).toBeNull());
  expect(mirrorInput.value).toBe("slack:C-draft");
});

it("does not replace a confirmed DM target with none when its session list is unavailable", async () => {
  api.getSessions.mockRejectedValue(new Error("offline"));
  api.getDmRoute.mockResolvedValue("saved-session-id");
  render(<InboxConfigure />);
  await screen.findByTestId("inbox-dm-read-error");
  const select = within(screen.getByTestId("inbox-dm-card")).getByRole("combobox") as HTMLSelectElement;
  expect(select.value).toBe("saved-session-id");
  expect(select.selectedOptions[0].textContent).toBe("saved-session-id");
});

it("ignores an older successful read after a newer refresh has confirmed another route", async () => {
  let finishOld!: (bindings: unknown[]) => void;
  api.getInboxRouting.mockReturnValueOnce(new Promise(resolve => { finishOld = resolve; }))
    .mockResolvedValue([{ name: "default", channel: "slack", target: "C-newer" }]);
  render(<InboxConfigure />);
  act(() => { window.dispatchEvent(new Event(INBOX_CHANGED)); });
  await screen.findByText("slack:C-newer");
  await act(async () => { finishOld([]); });
  expect(screen.getByText("slack:C-newer")).toBeTruthy();
  expect(screen.queryByText(i18n.t("inbox.cfgInAppOnly"))).toBeNull();
});
