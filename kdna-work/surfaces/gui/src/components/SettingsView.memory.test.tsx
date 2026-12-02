// Settings ▸ Preferences & Memory ▸ personal-memory master switch (Phase 2). The card pins the
// user-owned on/off contract: it reads memory_enabled from getSettings, calls
// setMemoryEnabled on toggle, and surfaces the over-capacity warning when the backend
// flags the committed memory as over threshold.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getSettings: vi.fn(),
    setMemoryEnabled: vi.fn(),
    getPersonalMemory: vi.fn(),
    getBoundedMemory: vi.fn(),
    getGrowthStatus: vi.fn(),
  };
});

import {
  getBoundedMemory,
  getGrowthStatus,
  getPersonalMemory,
  getSettings,
  setMemoryEnabled,
} from "../api";
import { SettingsView } from "./SettingsView";
import { initI18n } from "../i18n";

initI18n();

const getSettingsMock = getSettings as ReturnType<typeof vi.fn>;
const setMemoryMock = setMemoryEnabled as ReturnType<typeof vi.fn>;
const getPersonalMock = getPersonalMemory as ReturnType<typeof vi.fn>;
const getBoundedMock = getBoundedMemory as ReturnType<typeof vi.fn>;
const getGrowthMock = getGrowthStatus as ReturnType<typeof vi.fn>;

const BASE_SETTINGS = {
  provider: "openai",
  model: "m",
  models: ["m"],
  has_key: true,
  model_ready: true,
  source: "store",
  onboarded: true,
  surfaces: { cowork: true, chat: false, code: false },
  scratch_base: "/tmp",
  memory_enabled: true,
  memory_over_tripwire: false,
};

beforeEach(() => {
  vi.clearAllMocks();
  getPersonalMock.mockResolvedValue([]);
  getBoundedMock.mockImplementation(async (kind: "user_profile" | "agent_notes") => ({
    kind,
    entries: [],
    entry_count: 0,
    chars: 0,
    char_limit: kind === "user_profile" ? 1375 : 2200,
    remaining: kind === "user_profile" ? 1375 : 2200,
    full: false,
  }));
  getGrowthMock.mockResolvedValue({ reflection: { enabled: false }, proposals: [] });
});
afterEach(cleanup);

describe("personal-memory master switch (Phase 2)", () => {
  it("reads memory_enabled from settings and renders the card checked in the Memory tab", async () => {
    getSettingsMock.mockResolvedValue(BASE_SETTINGS);
    render(<SettingsView initialTab="memory" />);

    const toggle = await screen.findByTestId("memory-toggle");
    expect((toggle as HTMLInputElement).checked).toBe(true);
  });

  it("toggles OFF by calling setMemoryEnabled(false)", async () => {
    getSettingsMock.mockResolvedValue(BASE_SETTINGS);
    setMemoryMock.mockResolvedValue({ ok: true, memory_enabled: false });
    render(<SettingsView initialTab="memory" />);

    const toggle = await screen.findByTestId("memory-toggle");
    fireEvent.click(toggle);
    await waitFor(() => expect(setMemoryMock).toHaveBeenCalledWith(false));
  });

  it("shows the soft over-capacity warning when memory_over_tripwire is true", async () => {
    getSettingsMock.mockResolvedValue({ ...BASE_SETTINGS, memory_over_tripwire: true });
    render(<SettingsView initialTab="memory" />);

    const warning = await screen.findByText(/记忆已累积较多/);
    expect(warning).toBeTruthy();
  });
});
