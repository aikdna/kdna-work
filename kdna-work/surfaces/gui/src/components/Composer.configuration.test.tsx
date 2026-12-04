import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { Composer } from "./Composer";
import i18n, { initI18n } from "../i18n";

initI18n();
const targets: HTMLElement[] = [];
const props = (minimal = false) => {
  const target = document.createElement("div");
  if (minimal) { document.body.append(target); targets.push(target); }
  return {
    mode: "interactive", model: "model-a", models: ["model-a", "model-b"],
    modelLabels: { "model-a": "Model Alpha", "model-b": "Model Beta" },
    connected: true, modeReady: true, running: false, workspace: "/project",
    minimal, settingsActive: minimal, settingsTarget: minimal ? target : undefined,
    unattended: false, onUnattendedChange: vi.fn(),
    onModeChange: vi.fn(), onModelChange: vi.fn(), onSend: vi.fn(), onInterrupt: vi.fn(),
    retainedDraft: { current: { text: "Keep my draft", attachments: [
      { kind: "text" as const, name: "notes.txt", text: "Original attachment" },
    ] } },
  };
};
beforeEach(async () => {
  await i18n.changeLanguage("en");
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) })));
});
afterEach(() => {
  cleanup(); targets.splice(0).forEach(target => target.remove());
  vi.restoreAllMocks(); vi.unstubAllGlobals();
});

describe("Composer configuration access", () => {
  it.each(["zh", "en"])("shows clean model names without provider suffix and exposes manage-providers shortcut (%s)", async language => {
    await i18n.changeLanguage(language);
    const onConnectModel = vi.fn();
    const base = props();
    render(
      <Composer
        {...base}
        modelLabels={{
          "model-a": "Model Alpha · DeepSeek",
          "model-b": "Model Beta · DeepSeek",
        }}
        onConnectModel={onConnectModel}
      />,
    );
    const trigger = screen.getByRole("button", { name: "Model Alpha" });
    expect(trigger.textContent).not.toContain("DeepSeek");
    fireEvent.click(trigger);
    const menu = screen.getByRole("menu");
    // No bloated 4-line privacy hint wall inside the model picker.
    expect(menu.getAttribute("aria-describedby")).toBeNull();
    const manageBtn = screen.getByTestId("model-manage-providers");
    expect(manageBtn.textContent).toContain(language === "zh" ? "配置模型服务" : "Manage model providers");
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Model Beta" }));
    expect(base.onModelChange).toHaveBeenCalledWith("model-b");
    expect(base.onSend).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep my draft");
    // Footer shortcut jumps to model settings without sending the draft.
    fireEvent.click(trigger);
    fireEvent.click(screen.getByTestId("model-manage-providers"));
    expect(onConnectModel).toHaveBeenCalledTimes(1);
    expect(base.onSend).not.toHaveBeenCalled();
  });

  it.each([false, true])("dismisses its model menu with unfocused Escape without changing configuration (portaled=%s)", minimal => {
    const base = props(minimal);
    render(<Composer {...base} />);
    const trigger = screen.getByRole("button", { name: "Model Alpha" });
    fireEvent.click(trigger);
    (document.activeElement as HTMLElement).blur();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(base.onModelChange).not.toHaveBeenCalled();
    expect(base.onModeChange).not.toHaveBeenCalled();
    expect(base.onSend).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep my draft");
  });

  it.each(["usage", "permission", "space", "attachment"])("keeps model and %s menus exclusive on focusless clicks", sibling => {
    const base = props(), onPick = vi.fn(async () => null);
    const usage = { context: 3840, byModel: { "model-a": { input: 3000, output: 840, cache_read: 0, cache_write: 0 } } };
    render(<Composer {...base} space={{ label: "Project", onPick }} usage={usage} contextWindow={128000} />);
    const model = screen.getByRole("button", { name: "Model Alpha" });
    const other = sibling === "attachment" ? screen.getByRole("button", { name: i18n.t("composer.attach") })
      : screen.getByTestId(sibling === "usage" ? "usage-chip" : sibling === "space" ? "space-menu" : "permission-menu");
    const popup = () => sibling === "attachment" ? screen.queryByTestId("composer-attach-backdrop")
      : screen.queryByTestId(sibling === "usage" ? "usage-popover" : sibling === "space" ? "space-popover" : "mode-menu");

    fireEvent.click(model);
    fireEvent.click(other);
    expect(screen.queryByRole("menuitem", { name: "Model Beta" })).toBeNull();
    expect(popup()).toBeTruthy();
    expect(document.activeElement).toBe(other);
    // Return in the other direction without choosing any model, permission or workspace.
    fireEvent.click(model);
    expect(popup()).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: /Model Alpha/ }));
    expect(screen.getAllByRole("menu")).toHaveLength(1);
    expect(base.onModelChange).not.toHaveBeenCalled();
    expect(base.onModeChange).not.toHaveBeenCalled();
    expect(base.onUnattendedChange).not.toHaveBeenCalled();
    expect(base.onSend).not.toHaveBeenCalled();
    expect(onPick).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep my draft");
    expect(document.querySelector(".attach-chip")?.textContent).toContain("notes.txt");
  });

  it.each([false, true])("closes an open model menu when configuration becomes read-only (portaled=%s)", minimal => {
    const base = props(minimal);
    const view = render(<Composer {...base} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Edited draft, still here" } });
    fireEvent.click(screen.getByRole("button", { name: "Model Alpha" }));
    expect(screen.getByRole("menuitem", { name: "Model Beta" })).toBeTruthy();

    view.rerender(<Composer {...base} configurationDisabled />);
    expect(screen.queryByRole("menu")).toBeNull();
    const locked = screen.getByRole("button", { name: "Model Alpha" });
    expect(locked.matches(":disabled")).toBe(true);
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Edited draft, still here");
    expect(document.querySelector(".attach-chip")?.textContent).toContain("notes.txt");
    expect(base.retainedDraft.current.attachments[0].text).toBe("Original attachment");
    expect(base.onModelChange).not.toHaveBeenCalled();

    view.rerender(<Composer {...base} configurationDisabled={false} />);
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Model Alpha" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Model Beta" }));
    expect(base.onModelChange).toHaveBeenCalledWith("model-b");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Edited draft, still here");
    expect(base.onSend).not.toHaveBeenCalled();
  });

  it.each([false, true])("closes an open permission menu without changing its value or Inbox routing (portaled=%s)", minimal => {
    const base = props(minimal);
    const view = render(<Composer {...base} />);
    const trigger = screen.getByTestId("permission-menu");
    const originalLabel = trigger.textContent;
    fireEvent.click(trigger);
    expect(screen.getByTestId("mode-menu")).toBeTruthy();
    if (!minimal) expect(within(screen.getByTestId("mode-menu")).getByRole("switch").getAttribute("aria-checked")).toBe("false");

    view.rerender(<Composer {...base} configurationDisabled />);
    expect(screen.queryByTestId("mode-menu")).toBeNull();
    expect(trigger.matches(":disabled")).toBe(true);
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(trigger.textContent).toBe(originalLabel);
    fireEvent.click(trigger);
    expect(screen.queryByTestId("mode-menu")).toBeNull();
    expect(base.onModeChange).not.toHaveBeenCalled();
    expect(base.onUnattendedChange).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep my draft");
    expect(document.querySelector(".attach-chip")?.textContent).toContain("notes.txt");

    view.rerender(<Composer {...base} configurationDisabled={false} />);
    expect(screen.queryByTestId("mode-menu")).toBeNull();
    fireEvent.click(trigger);
    expect(screen.getByTestId("mode-menu")).toBeTruthy();
    if (!minimal) {
      fireEvent.click(within(screen.getByTestId("mode-menu")).getByRole("switch"));
      expect(base.onUnattendedChange).toHaveBeenCalledWith(true);
    }
  });

  it("keeps ordinary configuration editable while permission negotiation is not ready", () => {
    const base = props();
    render(<Composer {...base} modeReady={false} connected={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Model Alpha" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Model Beta" }));
    expect(base.onModelChange).toHaveBeenCalledWith("model-b");
    fireEvent.click(screen.getByTestId("permission-menu"));
    fireEvent.click(screen.getByText(i18n.t("composer.modeAuto")));
    expect(base.onModeChange).toHaveBeenCalledWith("auto");
    expect(base.onSend).not.toHaveBeenCalled();
  });

  it("keeps missing-model guidance readable without allowing configuration while read-only", () => {
    const base = props(), connect = vi.fn();
    render(<Composer {...base} modelReady={false} configurationDisabled onConnectModel={connect} />);
    const button = screen.getByRole("button", { name: i18n.t("composer.noModelAria") });
    expect(button.matches(":disabled")).toBe(true);
    expect(button.textContent).toContain(i18n.t("composer.noModel"));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep my draft");
    expect(connect).not.toHaveBeenCalled();
  });
});
