// SpaceSection — the rail's space model (owner design 2026-08-08):
//   · base mode (no folders) shows the DEFAULT SPACE row + hint;
//   · specified folders are peers (no primary chrome), each with its own RO/RW toggle;
//   · once the conversation has context (locked), the remove × is disabled with an
//     explanatory tooltip — folders are part of the context and can't be removed.
// zh is the product's primary voice (i18n default), so assertions use zh copy.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SpaceSection } from "./SpaceSection";
import { initI18n } from "../i18n";

initI18n();

vi.mock("../api", async () => {
  const actual = await vi.importActual<Record<string, unknown>>("../api");
  return {
    ...actual,
    getRoots: vi.fn(),
    getSettings: vi.fn().mockResolvedValue({ base_space: "~/.kdnawork" }),
    addRoot: vi.fn(),
    removeRoot: vi.fn(),
  };
});

import { getRoots } from "../api";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const base = { sessionId: "s1", openKey: 0 };

describe("SpaceSection", () => {
  it("base mode: default space row with hint, no folders", async () => {
    (getRoots as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    render(<SpaceSection {...base} />);
    expect(await screen.findByTestId("space-base")).toBeTruthy();
    expect(screen.getByText("默认空间", { selector: ".root-label" })).toBeTruthy();
    expect(screen.getByTestId("space-base-hint")).toBeTruthy();
  });

  it("specified folders are peers with their own toggles and remove buttons", async () => {
    (getRoots as ReturnType<typeof vi.fn>).mockResolvedValue([
      { path: "/ws/a", writable: true, label: "a", primary: true, exists: true },
      { path: "/ws/b", writable: false, label: "b", primary: false, exists: true },
    ]);
    render(<SpaceSection {...base} />);
    const rows = await screen.findAllByTitle("移除");
    expect(rows).toHaveLength(2); // both removable — no primary/secondary
    expect(screen.getByRole("button", { name: "读写" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "只读" })).toBeTruthy();
  });

  it("locked (conversation has context): remove buttons are disabled with a tooltip", async () => {
    (getRoots as ReturnType<typeof vi.fn>).mockResolvedValue([
      { path: "/ws/a", writable: true, label: "a", primary: true, exists: true },
    ]);
    render(<SpaceSection {...base} locked />);
    const remove = await screen.findByTestId("root-remove-locked");
    expect((remove as HTMLButtonElement).disabled).toBe(true);
    expect(remove.getAttribute("title")).toContain("无法移除");
  });

  it("default-space workspace + extras: the default space row shows alongside the folders", async () => {
    // Workspace is still the default space (no primary row) but the session has added
    // extras mid-conversation — the section shows the default space + the extras.
    (getRoots as ReturnType<typeof vi.fn>).mockResolvedValue([
      { path: "/ws/b", writable: false, label: "b", primary: false, exists: true },
    ]);
    render(<SpaceSection {...base} />);
    expect(await screen.findByTestId("space-base")).toBeTruthy();
    expect(screen.getByText("默认空间", { selector: ".root-label" })).toBeTruthy();
    expect(screen.getByText("/ws/b")).toBeTruthy();
    expect(screen.queryByTestId("space-base-hint")).toBeNull(); // hint is base-mode only
  });
});
