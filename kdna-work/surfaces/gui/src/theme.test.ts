// Theme default (owner decision 2026-09-16, spec §3 D9): a first start — and any start with no
// stored preference — is DARK. Light and Auto stay reachable from Settings ▸ 外观, and Auto is
// now stored as the literal "auto" (it used to be encoded as the absent key, which the default
// now owns).
import { afterEach, describe, expect, it, vi } from "vitest";

// theme.ts captures `window.matchMedia(...)` at MODULE LOAD (it must apply before anything else
// runs), so each case re-imports the module with the system appearance it wants to simulate.
async function loadTheme(systemIsDark: boolean) {
  vi.resetModules();
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: systemIsDark,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
  return await import("./theme");
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe("theme default", () => {
  it("has no stored preference on a first start → dark", async () => {
    const { getThemePref, initTheme } = await loadTheme(false); // even on a light Mac
    expect(localStorage.getItem("openwork-theme")).toBeNull();
    expect(getThemePref()).toBe("dark");
    initTheme();
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("keeps an explicit light choice, even on a dark system", async () => {
    const { getThemePref, setThemePref } = await loadTheme(true);
    setThemePref("light");
    expect(localStorage.getItem("openwork-theme")).toBe("light");
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(getThemePref()).toBe("light");
  });

  it("stores Auto explicitly and follows the system while it is selected", async () => {
    const dark = await loadTheme(true);
    dark.setThemePref("auto");
    expect(localStorage.getItem("openwork-theme")).toBe("auto");
    expect(dark.getThemePref()).toBe("auto");
    expect(document.documentElement.dataset.theme).toBe("dark");
    const light = await loadTheme(false);
    light.initTheme();
    expect(light.getThemePref()).toBe("auto");
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("falls back to dark for an unrecognized stored value", async () => {
    const { getThemePref } = await loadTheme(false);
    localStorage.setItem("openwork-theme", "solarized");
    expect(getThemePref()).toBe("dark");
  });

  it("keeps dark explicit when the system is light", async () => {
    const { getThemePref, setThemePref } = await loadTheme(false);
    setThemePref("dark");
    expect(localStorage.getItem("openwork-theme")).toBe("dark");
    expect(getThemePref()).toBe("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
});
