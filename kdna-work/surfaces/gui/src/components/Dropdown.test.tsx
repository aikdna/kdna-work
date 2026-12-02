import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Dropdown } from "./Dropdown";

const options = [
  { value: "a", label: "Model Alpha" },
  { value: "b", label: "Model Beta" },
  { value: "c", label: "Model Gamma" },
];
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const renderMenu = () => {
  const onChange = vi.fn();
  const view = render(<Dropdown value="b" options={options} onChange={onChange} />);
  const trigger = screen.getByRole("button", { name: "Model Beta" });
  return { ...view, trigger, onChange };
};

describe("Dropdown native menu focus", () => {
  it("returns keyboard confirmation to the trigger after notifying only the mock selection callback", () => {
    const { trigger, onChange } = renderMenu();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    const first = screen.getByRole("menuitem", { name: "Model Alpha" });
    expect(document.activeElement).toBe(first);
    // jsdom does not synthesize a button's native Enter click; detail=0 is that activation.
    fireEvent.keyDown(first, { key: "Enter" });
    fireEvent.click(first, { detail: 0 });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith("a");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it("owns focus on a click that did not focus its trigger and closes a body Escape", () => {
    const { trigger, onChange } = renderMenu();
    expect(document.activeElement).toBe(document.body);
    fireEvent.click(trigger);
    const selected = screen.getByRole("menuitem", { name: /Model Beta/ });
    expect(document.activeElement).toBe(selected);
    selected.blur();
    expect(document.activeElement).toBe(document.body);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("moves keyboard focus without choosing a model and lets Tab leave", async () => {
    const { trigger, onChange } = renderMenu();
    fireEvent.keyDown(trigger, { key: "ArrowUp" });
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Model Gamma" }));
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Model Alpha" }));
    fireEvent.keyDown(document.activeElement!, { key: "End" });
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Model Gamma" }));
    fireEvent.keyDown(document.activeElement!, { key: "Home" });
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Model Alpha" }));
    fireEvent.keyDown(document.activeElement!, { key: "Tab" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    expect(onChange).not.toHaveBeenCalled();
  });

  it.each(["pointerdown", "click"])("closes on an outside %s without returning focus", eventType => {
    const { trigger, onChange } = renderMenu();
    fireEvent.click(trigger);
    const destination = document.createElement("button");
    document.body.append(destination);
    // AX click can bypass both pointerdown and the visual backdrop. Neither path should
    // focus the opener while the user's next control is being activated.
    (document.activeElement as HTMLElement).blur();
    const focus = vi.spyOn(trigger, "focus");
    fireEvent(destination, new Event(eventType, { bubbles: true }));
    expect(screen.queryByRole("menu")).toBeNull();
    expect(focus).not.toHaveBeenCalled();
    destination.focus();
    expect(document.activeElement).toBe(destination);
    expect(onChange).not.toHaveBeenCalled();
    destination.remove();
  });

  it("yields consumed, composing, and unrelated-dialog Escape events", () => {
    const { trigger, onChange } = renderMenu();
    fireEvent.click(trigger);
    (document.activeElement as HTMLElement).blur();
    const consumed = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    consumed.preventDefault();
    fireEvent(document.body, consumed);
    fireEvent.keyDown(document.body, { key: "Escape", isComposing: true });
    expect(screen.getByRole("menu")).toBeTruthy();
    const modal = document.createElement("div");
    modal.setAttribute("aria-modal", "true");
    document.body.append(modal);
    const otherEscape = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    fireEvent(document.body, otherEscape);
    expect(otherEscape.defaultPrevented).toBe(false);
    expect(screen.getByRole("menu")).toBeTruthy();
    expect(document.activeElement).toBe(document.body);
    modal.remove();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("does not intercept Escape in an unrelated area or a hidden surface, and cleans up on unmount", () => {
    const { trigger, container, unmount } = renderMenu();
    fireEvent.click(trigger);
    const other = document.createElement("input");
    document.body.append(other);
    const elsewhere = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    fireEvent(other, elsewhere);
    expect(elsewhere.defaultPrevented).toBe(false);
    expect(screen.getByRole("menu")).toBeTruthy();
    container.hidden = true;
    const hiddenEscape = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    fireEvent(document.body, hiddenEscape);
    expect(hiddenEscape.defaultPrevented).toBe(false);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    unmount();
    const after = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    fireEvent(document.body, after);
    expect(after.defaultPrevented).toBe(false);
    other.remove();
  });
});
