import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { initI18n } from "./i18n";
import { ProjectWizard } from "./projectWizard";

initI18n();
let frameId = 0;
let frames: Map<number, FrameRequestCallback>;
let cancelFrame: ReturnType<typeof vi.fn>;

beforeEach(() => {
  frameId = 0;
  frames = new Map();
  vi.stubGlobal("requestAnimationFrame", vi.fn((callback: FrameRequestCallback) => {
    frames.set(++frameId, callback);
    return frameId;
  }));
  // Keep captured callbacks so an already queued stale frame can be replayed.
  cancelFrame = vi.fn();
  vi.stubGlobal("cancelAnimationFrame", cancelFrame);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function finishFrame(id: number) {
  const callback = frames.get(id);
  expect(callback).toBeTypeOf("function");
  act(() => callback!(0));
}

function openWizard() {
  const props = { onCreate: vi.fn(), onClose: vi.fn() };
  const view = render(<ProjectWizard open {...props} />);
  fireEvent.change(screen.getByTestId("wizard-name"), { target: { value: "仅保存界面草稿" } });
  fireEvent.change(screen.getByTestId("wizard-goal"), { target: { value: "不启动模型和任务" } });
  return { ...view, props };
}

function next() {
  const button = screen.getByTestId("wizard-next");
  button.focus();
  fireEvent.click(button);
  return frameId;
}

it("does not let a delayed step frame redirect input from the chosen employee duty", () => {
  openWizard();
  const pending = next();
  const name = screen.getByTestId("wizard-employee-name-0") as HTMLInputElement;
  const duty = screen.getByTestId("wizard-employee-duty-0") as HTMLInputElement;
  fireEvent.change(name, { target: { value: "材料编辑" } });
  duty.focus();
  finishFrame(pending);
  expect(document.activeElement).toBe(duty);
  const input = document.activeElement as HTMLInputElement;
  fireEvent.change(input, { target: { value: input.value + "核对出处，保留已确认内容" } });
  expect(name.value).toBe("材料编辑");
  expect(duty.value).toBe("核对出处，保留已确认内容");
});

it("cancels superseded step frames and keeps the latest keyboard-selected tab", () => {
  openWizard();
  const stale = next();
  fireEvent.keyDown(screen.getByTestId("wizard-step-employees"), { key: "ArrowRight" });
  const current = frameId;
  const tab = screen.getByTestId("wizard-step-run");
  expect(document.activeElement).toBe(tab);
  expect(cancelFrame).toHaveBeenCalledWith(stale);
  finishFrame(stale);
  expect(document.activeElement).toBe(tab);
  finishFrame(current);
  expect(document.activeElement).toBe(tab);
  expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(tab.id);
});

it("retires pending focus when closed or unmounted and does not reuse it after reopening", () => {
  const view = openWizard();
  const stale = next();
  fireEvent.change(screen.getByTestId("wizard-employee-name-0"), { target: { value: "材料编辑" } });
  view.rerender(<ProjectWizard open={false} {...view.props} />);
  expect(cancelFrame).toHaveBeenCalledWith(stale);
  view.rerender(<ProjectWizard open {...view.props} />);
  const tab = screen.getByTestId("wizard-step-employees");
  expect(document.activeElement).toBe(tab);
  finishFrame(stale);
  expect(document.activeElement).toBe(tab);
  expect((screen.getByTestId("wizard-employee-name-0") as HTMLInputElement).value).toBe("材料编辑");
  const unmounted = next();
  view.unmount();
  expect(cancelFrame).toHaveBeenCalledWith(unmounted);
  finishFrame(unmounted);
  expect(screen.queryByTestId("project-wizard")).toBeNull();
});

it("keeps valid next and previous panel focus and keyboard tab navigation", () => {
  const view = openWizard();
  finishFrame(next());
  expect(document.activeElement).toBe(screen.getByTestId("wizard-employee-name-0"));
  finishFrame(next());
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 2 }));
  const previous = screen.getByTestId("wizard-previous");
  previous.focus(); fireEvent.click(previous); finishFrame(frameId);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-employee-name-0"));
  previous.focus(); fireEvent.click(previous); finishFrame(frameId);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-name"));
  fireEvent.keyDown(screen.getByTestId("wizard-step-project"), { key: "ArrowRight" });
  finishFrame(frameId);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-step-employees"));
  expect(view.props.onCreate).not.toHaveBeenCalled();
});

it("does not reset scroll after keyboard navigation when the user already chose a field", () => {
  openWizard();
  const scroller = screen.getByTestId("project-wizard").closest(".page-scroll") as HTMLElement;
  const scroll = vi.fn((options: ScrollToOptions) => { scroller.scrollTop = options.top ?? 0; });
  Object.defineProperty(scroller, "scrollTo", { configurable: true, value: scroll });
  const projectTab = screen.getByTestId("wizard-step-project");
  projectTab.focus();
  fireEvent.keyDown(projectTab, { key: "ArrowRight" });
  const pending = frameId;
  const duty = screen.getByTestId("wizard-employee-duty-0");
  scroller.scrollTop = 180;
  duty.focus();
  finishFrame(pending);
  expect(document.activeElement).toBe(duty);
  expect(scroller.scrollTop).toBe(180);
  expect(scroll).not.toHaveBeenCalled();

  // A valid keyboard transition still scrolls its new panel to the beginning.
  const employeeTab = screen.getByTestId("wizard-step-employees");
  employeeTab.focus();
  fireEvent.keyDown(employeeTab, { key: "ArrowLeft" });
  finishFrame(frameId);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-step-project"));
  expect(scroll).toHaveBeenCalledWith({ top: 0 });
  expect(scroller.scrollTop).toBe(0);
});
