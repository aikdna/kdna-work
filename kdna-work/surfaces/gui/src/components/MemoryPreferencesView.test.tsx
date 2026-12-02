import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import {
  MemoryPreferencesView,
  type BoundedMemoryFileData,
  type BoundedMemoryKind,
  type MemoryPreferencesApi,
  type PersonalPreferenceEntry,
} from "./MemoryPreferencesView";

initI18n();

const FORBIDDEN_JARGON = [
  "kdna:me:preferences",
  "bounded_memory",
  "user_profile.md",
  "agent_notes.md",
  "tripwire",
  "axiom",
];

function makeMockApi(overrides: Partial<MemoryPreferencesApi> = {}) {
  let memoryEnabled = true;
  let personal: PersonalPreferenceEntry[] = [
    { one_sentence: "回复先给结论再给细节" },
    { one_sentence: "优先使用简体中文总结" },
  ];
  const boundedData: Record<BoundedMemoryKind, BoundedMemoryFileData> = {
    user_profile: {
      kind: "user_profile",
      entries: ["负责产品与工程双线推进", "周会固定在周二上午"],
      entry_count: 2,
      chars: 440,
      char_limit: 1375,
      remaining: 935,
      full: false,
    },
    agent_notes: {
      kind: "agent_notes",
      entries: ["该仓库测试优先跑 vitest 定向单测", "提交前不要改冻结历史文件"],
      entry_count: 2,
      chars: 660,
      char_limit: 2200,
      remaining: 1540,
      full: false,
    },
  };
  let autoEnabled = false;

  const api: MemoryPreferencesApi = {
    getMemorySettings: vi.fn(async () => ({
      memory_enabled: memoryEnabled,
      memory_over_tripwire: false,
    })),
    setMemoryEnabled: vi.fn(async (enabled: boolean) => {
      memoryEnabled = enabled;
      return { ok: true, memory_enabled: enabled };
    }),
    getPersonalPreferences: vi.fn(async () => [...personal]),
    savePersonalPreference: vi.fn(async (statement: string) => {
      personal = [...personal, { one_sentence: statement }];
      return { ok: true, saved: true };
    }),
    forgetPersonalPreference: vi.fn(async (subject: string) => {
      personal = personal.filter((item) => item.one_sentence !== subject);
      return { ok: true, removed: 1 };
    }),
    getBoundedMemory: vi.fn(async (kind: BoundedMemoryKind) => ({
      ...boundedData[kind],
      entries: [...boundedData[kind].entries],
    })),
    addBoundedMemory: vi.fn(async (kind: BoundedMemoryKind, entries: string[] | string) => {
      const next = Array.isArray(entries) ? entries : [entries];
      boundedData[kind] = {
        ...boundedData[kind],
        entries: [...boundedData[kind].entries, ...next],
      };
      return { ok: true, added: next.length };
    }),
    replaceBoundedMemory: vi.fn(async (kind: BoundedMemoryKind, entries: string[]) => {
      boundedData[kind] = {
        ...boundedData[kind],
        entries: [...entries],
        entry_count: entries.length,
      };
      return { ok: true, replaced: true, entries: entries.length };
    }),
    mergeBoundedMemory: vi.fn(async (kind: BoundedMemoryKind, indices: number[], merged: string) => {
      const picked = new Set(indices);
      const kept = boundedData[kind].entries.filter((_, idx) => !picked.has(idx + 1));
      const insertAt = Math.max(0, Math.min(...indices) - 1);
      const next = [...kept.slice(0, insertAt), merged, ...kept.slice(insertAt)];
      boundedData[kind] = {
        ...boundedData[kind],
        entries: next,
        entry_count: next.length,
      };
      return { ok: true, merged: indices.length, entries: next.length };
    }),
    forgetBoundedMemory: vi.fn(async (kind: BoundedMemoryKind, subject: string) => {
      const next = boundedData[kind].entries.filter((entry) => !entry.includes(subject));
      boundedData[kind] = {
        ...boundedData[kind],
        entries: next,
        entry_count: next.length,
      };
      return { ok: true, removed: 1, entries: next.length };
    }),
    getAutoOrganizeStatus: vi.fn(async () => ({
      enabled: autoEnabled,
      every_n_turns: 8,
      budget_blocked: false,
      proposal_count: 0,
    })),
    setAutoOrganizeEnabled: vi.fn(async (enabled: boolean) => {
      autoEnabled = enabled;
      return { ok: true, enabled };
    }),
    ...overrides,
  };

  return api;
}

beforeEach(async () => {
  await i18n.changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("MemoryPreferencesView", () => {
  it("preserves memory-card and memory-toggle contracts, toggles master switch, and shows soft over-capacity hint", async () => {
    const api = makeMockApi({
      getMemorySettings: vi.fn(async () => ({
        memory_enabled: true,
        memory_over_tripwire: true,
      })),
    });
    const onMemoryEnabledChange = vi.fn();

    render(<MemoryPreferencesView api={api} onMemoryEnabledChange={onMemoryEnabledChange} />);

    expect(screen.getByTestId("memory-card")).toBeTruthy();
    const toggle = (await screen.findByTestId("memory-toggle")) as HTMLInputElement;
    await waitFor(() => expect(toggle.checked).toBe(true));

    // Soft over-capacity notice preserves existing test text pattern without jargon.
    const notice = await screen.findByTestId("memory-over-capacity-notice");
    expect(notice.textContent).toMatch(/记忆已累积较多/);

    fireEvent.click(toggle);
    await waitFor(() => expect(api.setMemoryEnabled).toHaveBeenCalledWith(false));
    expect(onMemoryEnabledChange).toHaveBeenCalledWith(false);
    expect(await screen.findByTestId("memory-paused-notice")).toBeTruthy();
  });

  it("renders zero implementation jargon across all sections and error states", async () => {
    const api = makeMockApi({
      getMemorySettings: vi.fn(async () => ({
        memory_enabled: true,
        memory_over_tripwire: true,
      })),
      addBoundedMemory: vi.fn(async () => ({
        ok: false,
        error: "memory_full",
      })),
    });

    const { container } = render(
      <MemoryPreferencesView api={api} onOpenKdnaLibrary={vi.fn()} />,
    );

    await screen.findByText("回复先给结论再给细节");
    await screen.findByText("负责产品与工程双线推进");

    // Expand collapsible auto-organize section and trigger a full-capacity refusal.
    const disclosure = screen.getByTestId("memory-auto-organize");
    disclosure.setAttribute("open", "true");
    fireEvent.change(screen.getByTestId("memory-bounded-add-input-user_profile"), {
      target: { value: "超出容量的新条目" },
    });
    fireEvent.click(screen.getByTestId("memory-bounded-add-btn-user_profile"));
    await screen.findByTestId("memory-bounded-error-user_profile");

    const renderedText = (container.textContent || "").toLowerCase();
    for (const term of FORBIDDEN_JARGON) {
      expect(renderedText, `Forbidden implementation term leaked: ${term}`).not.toContain(term);
    }
  });

  it("adds and forgets long-term personal preferences", async () => {
    const api = makeMockApi();
    render(<MemoryPreferencesView api={api} />);

    await screen.findByText("回复先给结论再给细节");

    const input = screen.getByTestId("memory-personal-input");
    fireEvent.change(input, { target: { value: "表格金额保留两位小数" } });
    fireEvent.click(screen.getByTestId("memory-personal-add"));

    await waitFor(() =>
      expect(api.savePersonalPreference).toHaveBeenCalledWith("表格金额保留两位小数"),
    );
    expect(await screen.findByText("表格金额保留两位小数")).toBeTruthy();

    fireEvent.click(screen.getByTestId("memory-personal-forget-0"));
    await waitFor(() =>
      expect(api.forgetPersonalPreference).toHaveBeenCalledWith("回复先给结论再给细节"),
    );
    await waitFor(() => expect(screen.queryByText("回复先给结论再给细节")).toBeNull());
  });

  it("displays percentage capacity bars and supports replace, forget, and 1-based merge on bounded cards", async () => {
    const api = makeMockApi();
    render(<MemoryPreferencesView api={api} />);

    await screen.findByText("负责产品与工程双线推进");
    await screen.findByText("该仓库测试优先跑 vitest 定向单测");

    // Soft percentage progressbars (440/1375 = 32%, 660/2200 = 30%).
    const profileBar = screen.getByTestId("memory-capacity-bar-user_profile");
    const notesBar = screen.getByTestId("memory-capacity-bar-agent_notes");
    expect(profileBar.getAttribute("aria-valuenow")).toBe("32");
    expect(notesBar.getAttribute("aria-valuenow")).toBe("30");
    expect(screen.getByTestId("memory-bounded-user_profile").textContent).toContain("32%");

    // Inline edit -> calls replaceBoundedMemory with the updated full list.
    fireEvent.click(screen.getByTestId("memory-edit-user_profile-0"));
    const editInput = screen.getByTestId("memory-edit-input-user_profile-0");
    fireEvent.change(editInput, { target: { value: "负责产品、设计与工程统筹" } });
    fireEvent.click(screen.getByTestId("memory-edit-save-user_profile-0"));

    await waitFor(() =>
      expect(api.replaceBoundedMemory).toHaveBeenCalledWith("user_profile", [
        "负责产品、设计与工程统筹",
        "周会固定在周二上午",
      ]),
    );
    expect(await screen.findByText("负责产品、设计与工程统筹")).toBeTruthy();

    // Guided merge on agent_notes -> calls mergeBoundedMemory with 1-based indices [1, 2].
    fireEvent.click(screen.getByTestId("memory-merge-toggle-agent_notes"));
    fireEvent.click(screen.getByTestId("memory-merge-check-agent_notes-0"));
    fireEvent.click(screen.getByTestId("memory-merge-check-agent_notes-1"));
    const mergeInput = screen.getByTestId("memory-merge-input-agent_notes");
    fireEvent.change(mergeInput, { target: { value: "优先跑定向 vitest，且不改冻结历史文件" } });
    fireEvent.click(screen.getByTestId("memory-merge-submit-agent_notes"));

    await waitFor(() =>
      expect(api.mergeBoundedMemory).toHaveBeenCalledWith(
        "agent_notes",
        [1, 2],
        "优先跑定向 vitest，且不改冻结历史文件",
      ),
    );
    expect(await screen.findByText("优先跑定向 vitest，且不改冻结历史文件")).toBeTruthy();

    // Delete entry -> calls forgetBoundedMemory.
    fireEvent.click(screen.getByTestId("memory-forget-user_profile-1"));
    await waitFor(() =>
      expect(api.forgetBoundedMemory).toHaveBeenCalledWith("user_profile", "周会固定在周二上午"),
    );
  });

  it("toggles collapsible auto-organize and triggers onOpenKdnaLibrary boundary link", async () => {
    const api = makeMockApi();
    const onOpenKdnaLibrary = vi.fn();
    render(<MemoryPreferencesView api={api} onOpenKdnaLibrary={onOpenKdnaLibrary} />);

    const autoSection = await screen.findByTestId("memory-auto-organize");
    const switchBtn = within(screen.getByTestId("memory-auto-organize-toggle")).getByRole("switch");
    expect(switchBtn.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(switchBtn);
    await waitFor(() => expect(api.setAutoOrganizeEnabled).toHaveBeenCalledWith(true));
    await waitFor(() => expect(switchBtn.getAttribute("aria-checked")).toBe("true"));
    expect(autoSection.textContent).toContain("已开启");

    const openLib = screen.getByTestId("memory-open-kdna-library");
    fireEvent.click(openLib);
    expect(onOpenKdnaLibrary).toHaveBeenCalledTimes(1);
  });

  it("supports English fallback and custom t prop override", async () => {
    await i18n.changeLanguage("en");
    const api = makeMockApi();
    const customT = (key: string) => (key === "memoryCenter.aboutMeTitle" ? "Custom About Me" : key);
    render(<MemoryPreferencesView api={api} t={customT} onOpenKdnaLibrary={vi.fn()} />);

    expect(await screen.findByText("Custom About Me")).toBeTruthy();
    expect(screen.getByText("Assistant working notes")).toBeTruthy();
    expect(screen.getByText("Open KDNA judgment library")).toBeTruthy();
  });
});
