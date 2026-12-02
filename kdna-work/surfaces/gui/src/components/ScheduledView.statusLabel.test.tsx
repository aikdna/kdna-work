// WF-24 / `automation-time`.status-honest (V run 20260925T140718Z-b1ede361): with the task
// *enabled but idle* the row read 「运行中 · 下次 …」 — the label said "running" while nothing was.
// The English key was `activeNext` ("Active · next …"), so the honest reading of the state is
// "enabled", not "running". RED before the copy fix: the row contains 运行中 for an idle task.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import i18next from "i18next";
import { initI18n } from "../i18n";

const api = vi.hoisted(() => ({
  getAutomation: vi.fn(), getAutomations: vi.fn(), markAutomationSeen: vi.fn(),
  updateAutomation: vi.fn(), deleteAutomation: vi.fn(), createAutomation: vi.fn(),
}));
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n();

beforeEach(() => {
  api.markAutomationSeen.mockImplementation(() => new Promise(() => {}));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("scheduled task status label", () => {
  it("the enabled-next copy says 已启用, never 运行中", () => {
    const line = i18next.t("auto.activeNext", { time: "明天 09:00" });
    expect(line).toContain("已启用");
    expect(line).not.toContain("运行中");
  });

  it("a paused task still reads as 已暂停", () => {
    expect(i18next.t("auto.paused")).toContain("已暂停");
  });
});
