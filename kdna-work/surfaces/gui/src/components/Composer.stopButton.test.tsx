import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Composer } from "./Composer";
import i18n, { initI18n } from "../i18n";

initI18n();

// WF-24/R3 (Owner 2026-09-25): the running-state button carried only the text button's class, so
// its single stop icon sat off-centre in the white disc (V's composer-stop-state-crop). The idle
// send button declares its own square, centred shape; the stop button now does too in minimal mode.
const props = (extra: Record<string, unknown> = {}) => ({
  mode: "interactive", model: "deepseek-flash", running: true, connected: true, minimal: true,
  sessionId: "s1", resetKey: "s1", onSend: vi.fn(), onInterrupt: vi.fn(),
  onModeChange: vi.fn(), onModelChange: vi.fn(), ...extra,
});

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ workspaces: [] }) })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("composer stop button", () => {
  it("centres the stop icon like the send button does", () => {
    render(<Composer {...(props() as any)} />);
    const stop = screen.getByTestId("composer-stop");
    const cls = stop.className;
    expect(cls).toContain("rounded-full");
    expect(cls).toContain("grid");
    expect(cls).toContain("place-items-center");
    expect(cls).toContain("w-7");
    expect(cls).toContain("h-7");
  });

  it("stays clickable for out-of-band hard stop even when websocket is disconnected", () => {
    const onInterrupt = vi.fn();
    render(<Composer {...(props({ connected: false, onInterrupt }) as any)} />);
    const stop = screen.getByTestId("composer-stop") as HTMLButtonElement;
    expect(stop.disabled).toBe(false);
    fireEvent.click(stop);
    expect(onInterrupt).toHaveBeenCalledOnce();
  });
});
