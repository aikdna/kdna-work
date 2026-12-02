import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { SlackDetail } from "./SlackDetail";
import { initI18n } from "../../i18n";
import type { Connector } from "../../api";

const api = vi.hoisted(() => ({ getSubscriptions: vi.fn(), getSlackDirectory: vi.fn(), allowUser: vi.fn(), addSlackApprovalOwner: vi.fn() }));
vi.mock("../../api", async original => ({ ...await original<typeof import("../../api")>(), ...api }));
initI18n();
const connector = { name: "slack", title: "Slack", connected: true, available: true, mode: "manual", account: "Synthetic workspace",
  allowed_users: [], approval_owner_ids: [], tools: [], fields: [], instructions: [], unauthorized: [] } as unknown as Connector;
beforeEach(() => {
  vi.resetAllMocks();
  api.getSubscriptions.mockResolvedValue([]);
  api.getSlackDirectory.mockResolvedValue({ ok: true, members: [{ id: "SYNTHETIC_USER", name: "Synthetic Person", handle: "synthetic", guest: false }] });
  api.allowUser.mockResolvedValue({ ok: true }); api.addSlackApprovalOwner.mockResolvedValue({ ok: true });
});
afterEach(cleanup);

it.each([false, true])("native keyboard activation keeps the exact %s owner/allow-list target", async owner => {
  const changed = vi.fn(); render(<SlackDetail c={connector} cloud={null} slack={null} onChanged={changed}/>);
  const trigger = screen.getByTestId(owner ? "add-approval-owner" : "add-person-default");
  trigger.focus(); fireEvent.click(trigger);
  const candidate = await screen.findByTestId("pick-person-SYNTHETIC_USER");
  candidate.focus();
  // Native Enter/Space activation dispatches click without mousedown; dispatch that
  // activation event directly (jsdom does not implement keyboard default actions).
  fireEvent.click(candidate, { detail: 0 });
  const called = owner ? api.addSlackApprovalOwner : api.allowUser;
  await waitFor(() => expect(called).toHaveBeenCalledTimes(1));
  if (owner) expect(called).toHaveBeenCalledWith("SYNTHETIC_USER", "Synthetic Person");
  else expect(called).toHaveBeenCalledWith("slack", "SYNTHETIC_USER", null, "Synthetic Person");
  expect(owner ? api.allowUser : api.addSlackApprovalOwner).not.toHaveBeenCalled();
  expect(changed).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("person-picker")).toBeNull();
  expect(document.activeElement).toBe(trigger);
});

it("Escape from a candidate closes without changing permissions and restores the picker entry", async () => {
  render(<SlackDetail c={connector} cloud={null} slack={null} onChanged={() => {}}/>);
  const trigger = screen.getByTestId("add-person-default"); fireEvent.click(trigger);
  const candidate = await screen.findByTestId("pick-person-SYNTHETIC_USER"); candidate.focus();
  fireEvent.keyDown(candidate, { key: "Escape" });
  expect(screen.queryByTestId("person-picker")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  expect(api.allowUser).not.toHaveBeenCalled(); expect(api.addSlackApprovalOwner).not.toHaveBeenCalled();
});

it("a refusal preserves the search and candidate without pretending a permission was added", async () => {
  api.allowUser.mockResolvedValue({ ok: false, error: "Synthetic refusal" });
  const changed = vi.fn(); render(<SlackDetail c={connector} cloud={null} slack={null} onChanged={changed}/>);
  fireEvent.click(screen.getByTestId("add-person-default"));
  const input = screen.getByTestId("person-picker").querySelector("input")!;
  fireEvent.change(input, { target: { value: "Synthetic" } });
  const candidate = await screen.findByTestId("pick-person-SYNTHETIC_USER"); fireEvent.click(candidate, { detail: 0 });
  await screen.findByText("Synthetic refusal");
  expect(input.value).toBe("Synthetic"); expect(screen.getByTestId("person-picker")).toBeTruthy();
  expect(changed).not.toHaveBeenCalled();
});
