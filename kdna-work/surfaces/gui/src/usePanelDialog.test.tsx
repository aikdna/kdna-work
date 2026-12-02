import { useRef, useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { usePanelDialog, usePanelNarrow } from "./usePanelDialog";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
function Scene() {
  const [a, setA] = useState(false), [b, setB] = useState(false);
  const first = useRef<HTMLElement>(null), second = useRef<HTMLElement>(null);
  usePanelDialog(first, a, "first", () => setA(false));
  usePanelDialog(second, b, "second", () => setB(false));
  return <div><button onClick={() => setA(true)}>Open first</button><main data-testid="background">Conversation</main>
    <section ref={first} hidden={!a} tabIndex={-1}><button onClick={() => setA(false)}>Close first</button><button onClick={() => setB(true)}>Open second</button></section>
    <section ref={second} hidden={!b} tabIndex={-1}><button onClick={() => setB(false)}>Close second</button></section></div>;
}
it("makes the background inert, traps focus and restores the initiating button on Escape", async () => {
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  render(<Scene/>);
  const trigger = screen.getByText("Open first"); trigger.focus(); fireEvent.click(trigger);
  expect(screen.getByTestId("background").inert).toBe(true);
  expect(document.activeElement).toBe(screen.getByText("Close first"));
  fireEvent.keyDown(document.activeElement!, {key:"Tab",shiftKey:true});
  expect(document.activeElement).toBe(screen.getByText("Open second"));
  fireEvent.keyDown(document.activeElement!, {key:"Escape"});
  expect(screen.getByTestId("background").inert).toBeFalsy();
  await waitFor(() => expect(document.activeElement).toBe(trigger));
});
it("releases the previous modal before opening another without leaving inert background behind", async () => {
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  render(<Scene/>); screen.getByText("Open first").focus(); fireEvent.click(screen.getByText("Open first"));
  fireEvent.click(screen.getByText("Open second"));
  expect(screen.getByText("Close first").closest("section")?.hidden).toBe(true);
  expect(screen.getByTestId("background").inert).toBe(true);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByText("Close second")));
  fireEvent.keyDown(screen.getByText("Close second"), {key:"Escape"});
  expect(screen.getByTestId("background").inert).toBeFalsy();
});
it.each(["display", "visibility", "inert", "disabled", "removed"])("never restores focus to a %s initiating control", async reason => {
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  render(<Scene/>);const trigger=screen.getByText("Open first");trigger.focus();fireEvent.click(trigger);
  const focus=vi.spyOn(trigger,"focus");
  if(reason==="display")trigger.style.display="none";
  else if(reason==="visibility")trigger.style.visibility="hidden";
  else if(reason==="inert")trigger.parentElement!.inert=true;
  else if(reason==="disabled")(trigger as HTMLButtonElement).disabled=true;
  else trigger.remove();
  fireEvent.keyDown(screen.getByText("Close first"),{key:"Escape"});await act(async()=>{});
  expect(focus).not.toHaveBeenCalled();expect(document.activeElement).not.toBe(trigger);
});
it("does not reclaim focus after a new destination has deliberately focused its control",async()=>{
  vi.spyOn(HTMLElement.prototype,"getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  render(<><Scene/><button>New destination</button></>);const trigger=screen.getByText("Open first");trigger.focus();fireEvent.click(trigger);
  fireEvent.keyDown(screen.getByText("Close first"),{key:"Escape"});
  const destination=screen.getByText("New destination");destination.focus();await act(async()=>{});
  expect(document.activeElement).toBe(destination);
});

it("releases modal ownership when the conversation becomes hidden instead of treating zero width as narrow", () => {
  let width = 1000, resize = () => {};
  vi.stubGlobal("ResizeObserver", class { constructor(callback: () => void) { resize = callback; } observe() {} disconnect() {} });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => ({width} as DOMRect));
  function AdaptiveScene() {
    const ref = useRef<HTMLElement>(null);
    const narrow = usePanelNarrow(ref, ".test-conversation", 800);
    usePanelDialog(ref, narrow, "adaptive", () => {});
    return <div className="test-conversation"><button data-testid="restore-viewer">Restore viewer</button>
      <section ref={ref} tabIndex={-1} data-testid="adaptive-overview"><button>Close overview</button></section></div>;
  }
  render(<AdaptiveScene/>);
  expect(screen.getByTestId("restore-viewer").inert).toBeFalsy();
  act(() => { width = 500; resize(); });
  expect(screen.getByTestId("restore-viewer").inert).toBe(true);
  act(() => { width = 0; resize(); });
  expect(screen.getByTestId("restore-viewer").inert).toBeFalsy();
});
