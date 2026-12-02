import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BrandMark } from "./BrandMark";

const ORIGIN = 10_000;
let clock: number;
let frameId: number;
let frames: Map<number, FrameRequestCallback>;
let reduced: boolean;
let cancelFrame: ReturnType<typeof vi.fn>;

beforeEach(() => {
  clock = ORIGIN;
  frameId = 0;
  frames = new Map();
  reduced = false;
  vi.spyOn(performance, "now").mockImplementation(() => clock);
  vi.stubGlobal("requestAnimationFrame", vi.fn((callback: FrameRequestCallback) => {
    frames.set(++frameId, callback);
    return frameId;
  }));
  cancelFrame = vi.fn((id: number) => { frames.delete(id); });
  vi.stubGlobal("cancelAnimationFrame", cancelFrame);
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    matches: reduced && query === "(prefers-reduced-motion: reduce)", media: query,
    onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

// Execute only the browser callbacks actually queued for this frame. Time can
// pass without intervening renders; the real SVG owns completion and the spy records it.
function frameAt(elapsedMilliseconds: number) {
  clock = ORIGIN + elapsedMilliseconds;
  const callbacks = [...frames.values()];
  frames.clear();
  act(() => { for (const callback of callbacks) callback(clock); });
}

function ring(container: HTMLElement) {
  return container.querySelector<SVGCircleElement>("svg > g > circle")!;
}
function displacement(container: HTMLElement) {
  const transform = container.querySelector("svg > g")!.getAttribute("transform")!;
  return Number(transform.match(/^translate\(([^ ]+) 0\)$/)![1]);
}
function expectRestoredMark(container: HTMLElement) {
  expect(ring(container).getAttribute("stroke")).toBe("#ffffff");
  expect(ring(container).getAttribute("opacity")).toBe("1");
  expect(displacement(container)).toBeCloseTo(0, 8);
  expect([...container.querySelectorAll("svg > g > g > circle")].map(ball => ball.getAttribute("opacity")))
    .toEqual(Array(12).fill("0"));
  expect(container.querySelectorAll("svg > line")).toHaveLength(3);
}

it("finishes at the elapsed deadline with two sparse frames instead of waiting for 21 frames", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="finish" onComplete={done}/>);
  frameAt(1000);
  expect(done).not.toHaveBeenCalled();
  frameAt(2000);
  expect(done).toHaveBeenCalledTimes(1);
  expectRestoredMark(view.container);
  expect(frames.size).toBe(0);
  frameAt(60_000);
  expect(done).toHaveBeenCalledTimes(1);
});

it("catches up when the first frame arrives after the complete tail duration", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="finish" onComplete={done}/>);
  frameAt(60_000);
  expect(done).toHaveBeenCalledTimes(1);
  expectRestoredMark(view.container);
  expect(frames.size).toBe(0);
});

it("carries elapsed time across the bridge into the yellow-ring phase", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="finish" onComplete={done}/>);
  frameAt(600);
  expect(done).not.toHaveBeenCalled();
  expect(ring(view.container).getAttribute("stroke")).toBe("#ffc107");
  const opacity = Number(ring(view.container).getAttribute("opacity"));
  expect(opacity).toBeGreaterThan(0);
  expect(opacity).toBeLessThan(1);
  expect(frames.size).toBe(1);
});

it("keeps the normal-frame tail and restored endpoint, completing only once", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="finish" onComplete={done}/>);
  for (let elapsed = 16; elapsed <= 1984; elapsed += 16) frameAt(elapsed);
  expect(done).not.toHaveBeenCalled();
  frameAt(2000);
  expect(done).toHaveBeenCalledTimes(1);
  expectRestoredMark(view.container);
  expect(frames.size).toBe(0);
  view.rerender(<BrandMark mode="finish" size={120} onComplete={done}/>);
  frameAt(3000);
  expect(done).toHaveBeenCalledTimes(1);
});

it("bridges from the live working pose without resetting it and carries the bridge remainder", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="working" onComplete={done}/>);
  frameAt(0);
  const from = displacement(view.container);
  expect(Math.abs(from)).toBeGreaterThan(1);
  const workingFrame = frameId;
  view.rerender(<BrandMark mode="finish" onComplete={done}/>);
  expect(cancelFrame).toHaveBeenCalledWith(workingFrame);
  expect(displacement(view.container)).toBe(from);
  frameAt(16);
  expect(Math.abs(displacement(view.container))).toBeGreaterThan(0);
  expect(Math.abs(displacement(view.container))).toBeLessThan(Math.abs(from));
  frameAt(350);
  expect(displacement(view.container)).toBeCloseTo(0, 6);
  expect(done).not.toHaveBeenCalled();
  frameAt(2000);
  expect(done).toHaveBeenCalledTimes(1);
  expectRestoredMark(view.container);
});

it("cancels the owned pending frame on unmount without late completion", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="finish" onComplete={done}/>);
  frameAt(100);
  const pending = frameId;
  expect(frames.has(pending)).toBe(true);
  view.unmount();
  expect(cancelFrame).toHaveBeenCalledWith(pending);
  expect(frames.size).toBe(0);
  frameAt(60_000);
  expect(done).not.toHaveBeenCalled();
});

it("preserves static and indefinitely working behavior without a finish callback", () => {
  const done = vi.fn();
  const view = render(<BrandMark mode="static" onComplete={done}/>);
  expectRestoredMark(view.container);
  expect(frames.size).toBe(0);
  view.rerender(<BrandMark mode="working" onComplete={done}/>);
  frameAt(1000);
  expect(ring(view.container).getAttribute("opacity")).toBe("0");
  expect(ring(view.container).getAttribute("stroke")).toBe("#ffffff");
  frameAt(100_000);
  expect(ring(view.container).getAttribute("opacity")).toBe("0");
  expect(ring(view.container).getAttribute("stroke")).toBe("#ffffff");
  expect(frames.size).toBe(1);
  expect(done).not.toHaveBeenCalled();
});

it("keeps reduced-motion static and working still, and finishes immediately only in finish mode", () => {
  reduced = true;
  const done = vi.fn();
  const view = render(<BrandMark mode="working" onComplete={done}/>);
  expectRestoredMark(view.container);
  expect(frames.size).toBe(0);
  expect(done).not.toHaveBeenCalled();
  view.rerender(<BrandMark mode="static" onComplete={done}/>);
  expect(done).not.toHaveBeenCalled();
  view.rerender(<BrandMark mode="finish" onComplete={done}/>);
  expect(done).toHaveBeenCalledTimes(1);
  expectRestoredMark(view.container);
  expect(frames.size).toBe(0);
  view.rerender(<BrandMark mode="finish" size={120} onComplete={done}/>);
  frameAt(60_000);
  expect(done).toHaveBeenCalledTimes(1);
});
