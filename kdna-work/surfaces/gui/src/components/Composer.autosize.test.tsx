import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Composer } from "./Composer";
import i18n, { initI18n } from "../i18n";

initI18n();
beforeEach(async () => {
  await i18n.changeLanguage("en");
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) })));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function geometry(initialWidth = 280, initialHeight = 64) {
  let width = initialWidth, contentHeight = initialHeight;
  const observers: FakeObserver[] = [];
  class FakeObserver {
    elements = new Set<Element>();
    constructor(readonly callback: ResizeObserverCallback) { observers.push(this); }
    observe = (element: Element) => { this.elements.add(element); };
    unobserve = (element: Element) => { this.elements.delete(element); };
    disconnect = vi.fn(() => this.elements.clear());
  }
  vi.stubGlobal("ResizeObserver", FakeObserver);
  vi.spyOn(HTMLTextAreaElement.prototype, "getBoundingClientRect").mockImplementation(() => ({
    width, height: contentHeight, x: 0, y: 0, top: 0, left: 0,
    right: width, bottom: contentHeight, toJSON: () => ({}),
  }));
  const reads = vi.spyOn(HTMLTextAreaElement.prototype, "scrollHeight", "get").mockImplementation(() => contentHeight);
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation(element => {
    const style = computed(element);
    if (element instanceof HTMLTextAreaElement) style.setProperty("line-height", "24px");
    return style;
  });
  return {
    reads, observers,
    resize(nextWidth: number, nextHeight: number) {
      width = nextWidth; contentHeight = nextHeight;
      act(() => observers.filter(observer => [...observer.elements].some(element => element instanceof HTMLTextAreaElement))
        .forEach(observer => observer.callback([], observer as unknown as ResizeObserver)));
    },
  };
}
const props = (minimal = false) => ({
  minimal, mode: "interactive", model: "test-model", models: ["test-model"],
  connected: true, running: false, onModeChange: vi.fn(), onModelChange: vi.fn(),
  onSend: vi.fn(), onInterrupt: vi.fn(),
  retainedDraft: { current: { text: "The same draft wraps as its actual width changes.", attachments: [
    { kind: "text" as const, name: "notes.txt", text: "Keep this material" },
  ] } },
});

describe("Composer textarea autosize", () => {
  it.each([false, true])("remeasures actual textarea width within one density bucket (minimal=%s)", minimal => {
    const layout = geometry(), base = props(minimal);
    render(<Composer {...base} />);
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(textarea.style.height).toBe("64px");
    // Only the textarea observer fires. The card's density bucket and draft do not change.
    layout.resize(240, 88);
    expect(textarea.style.height).toBe("88px");
    expect(textarea.style.overflowY).toBe("hidden");
    expect(textarea.value).toBe(base.retainedDraft.current.text);
    expect(document.querySelector(".attach-chip")?.textContent).toContain("notes.txt");
    const reads = layout.reads.mock.calls.length;
    layout.resize(240, 88);
    expect(layout.reads).toHaveBeenCalledTimes(reads);
    expect(base.onSend).not.toHaveBeenCalled();
  });

  it("keeps its height while hidden and remeasures on restoration at the same width", () => {
    const layout = geometry(280, 88);
    render(<Composer {...props()} />);
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(textarea.style.height).toBe("88px");
    layout.resize(0, 0);
    expect(textarea.style.height).toBe("88px");
    fireEvent.change(textarea, { target: { value: "A longer draft restored while the column is hidden" } });
    expect(textarea.style.height).toBe("88px");
    layout.resize(280, 120);
    expect(textarea.style.height).toBe("120px");
    expect(textarea.value).toBe("A longer draft restored while the column is hidden");
  });

  it("keeps long drafts scrollable, shrinks after widening, and disconnects on unmount", () => {
    const layout = geometry(240, 300);
    const view = render(<Composer {...props()} />);
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(textarea.style.height).toBe("192px");
    expect(textarea.style.overflowY).toBe("auto");
    layout.resize(440, 64);
    expect(textarea.style.height).toBe("64px");
    expect(textarea.style.overflowY).toBe("hidden");
    view.unmount();
    expect(layout.observers.length).toBeGreaterThan(0);
    layout.observers.forEach(observer => expect(observer.disconnect).toHaveBeenCalled());
  });
});
