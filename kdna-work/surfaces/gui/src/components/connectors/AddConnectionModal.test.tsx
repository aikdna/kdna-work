import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AddConnectionModal } from "./AddConnectionModal";
import { ConnectorsList } from "./ConnectorsList";
import { AvailableDetail } from "./AvailableDetail";
import { initI18n } from "../../i18n";
import type { Connector } from "../../api";

const api = vi.hoisted(() => ({ connectConnector: vi.fn() }));
vi.mock("../../api", async original => ({ ...await original<typeof import("../../api")>(), ...api }));
initI18n();
const slack = { name: "slack", title: "Slack", fields: [], instructions: [], tools: [], available: true,
  connected: false, allowed_users: [] } as unknown as Connector;

beforeEach(() => {
  api.connectConnector.mockReset().mockResolvedValue({ ok: false, error: "Synthetic refusal" });
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function Scene({ changed = () => {} }: { changed?: () => void }) {
  const [open, setOpen] = useState(false);
  return <><button onClick={() => setOpen(true)}>Open connection</button><button data-testid="other-action">Background action</button>
    {open && <AddConnectionModal c={slack} cloud={null} onClose={() => setOpen(false)} onChanged={changed}/>}</>;
}
function open() {
  const trigger = screen.getByText("Open connection"); trigger.focus(); fireEvent.click(trigger); return trigger;
}

it("contains focus, makes the background inert and returns to the entry on Escape without connecting", async () => {
  render(<Scene/>); const trigger = open();
  const dialog = screen.getByRole("dialog");
  expect(dialog.getAttribute("aria-modal")).toBe("true");
  const ancestors: HTMLElement[] = []; let node: HTMLElement | null = screen.getByTestId("other-action");
  while (node) { ancestors.push(node); node = node.parentElement; }
  expect(ancestors.some(element => element.inert)).toBe(true);
  expect(dialog.contains(document.activeElement)).toBe(true);
  const first = document.activeElement!;
  fireEvent.keyDown(first, { key: "Tab", shiftKey: true });
  expect(dialog.contains(document.activeElement)).toBe(true);
  expect(document.activeElement).not.toBe(first);
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(trigger));
  expect(api.connectConnector).not.toHaveBeenCalled();
});
it.each(["list","detail"])("returns to the real %s Connect entry after a mouse-style click without focus",async page=>{
  const changed=vi.fn();
  render(page==="list"?<ConnectorsList connectors={[slack]} cloud={null} slack={null} onOpen={()=>{}} onChanged={changed}/>:<AvailableDetail c={slack} cloud={null} onChanged={changed}/>);
  const trigger=page==="list"?screen.getByRole("button",{name:"连接 Slack"}):screen.getByTestId("available-connect");
  expect(document.activeElement).toBe(document.body);fireEvent.click(trigger);
  expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
  fireEvent.keyDown(document.activeElement!,{key:"Escape"});await waitFor(()=>expect(document.activeElement).toBe(trigger));
  expect(changed).not.toHaveBeenCalled();expect(api.connectConnector).not.toHaveBeenCalled();
});

it("keeps a failed manual draft when visiting the one-click pane and submits the same connector fields", async () => {
  const changed = vi.fn(); render(<Scene changed={changed}/>); open();
  fireEvent.click(screen.getByTestId("modal-pane-manual"));
  const inputs = Array.from(screen.getByRole("dialog").querySelectorAll<HTMLInputElement>('input[type="password"]'));
  fireEvent.change(inputs[0], { target: { value: "synthetic-bot" } });
  fireEvent.change(inputs[1], { target: { value: "synthetic-app" } });
  fireEvent.click(screen.getByRole("button", { name: "连接" }));
  await screen.findByText("Synthetic refusal");
  expect(api.connectConnector).toHaveBeenCalledTimes(1);
  expect(api.connectConnector).toHaveBeenCalledWith("slack", { bot_token: "synthetic-bot", app_token: "synthetic-app" });
  expect(changed).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("modal-pane-one"));
  fireEvent.click(screen.getByTestId("modal-pane-manual"));
  const returned = Array.from(screen.getByRole("dialog").querySelectorAll<HTMLInputElement>('input[type="password"]'));
  expect(returned.map(input => input.value)).toEqual(["synthetic-bot", "synthetic-app"]);
  expect(screen.getByText("Synthetic refusal")).toBeTruthy();
  api.connectConnector.mockResolvedValueOnce({ ok: true });
  fireEvent.click(screen.getByRole("button", { name: "连接" }));
  await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(api.connectConnector).toHaveBeenCalledTimes(2);
});
