import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import {
  addBoundedMemory,
  forgetBoundedMemory,
  forgetPersonalMemory,
  getBoundedMemory,
  getGrowthStatus,
  getPersonalMemory,
  getSettings,
  mergeBoundedMemory,
  replaceBoundedMemory,
  savePersonalMemory,
  setGrowthEnabled,
  setMemoryEnabled,
  type BoundedMemoryFile,
  type BoundedMemoryKind,
  type MemoryMutationResult,
  type PersonalMemoryEntry,
} from "../api";
import { Icon } from "./Icon";
import { MemoryConsolidationCard, type MemoryConsolidationApi } from "./MemoryConsolidationCard";
import { Toggle } from "./Toggle";
import "./MemoryPreferencesView.css";

export type { BoundedMemoryKind, MemoryMutationResult };
export type PersonalPreferenceEntry = PersonalMemoryEntry;
export type BoundedMemoryFileData = BoundedMemoryFile;

export interface MemorySettingsSnapshot {
  memory_enabled?: boolean;
  memory_over_tripwire?: boolean;
}

export interface AutoOrganizeStatus {
  enabled: boolean;
  every_n_turns?: number;
  budget_blocked?: boolean;
  proposal_count?: number;
}

export interface MemoryPreferencesApi {
  getMemorySettings: () => Promise<MemorySettingsSnapshot>;
  setMemoryEnabled: (enabled: boolean) => Promise<{ ok: boolean; memory_enabled?: boolean; error?: string }>;
  getPersonalPreferences: () => Promise<PersonalPreferenceEntry[]>;
  savePersonalPreference: (statement: string) => Promise<MemoryMutationResult>;
  forgetPersonalPreference: (subject: string) => Promise<MemoryMutationResult>;
  getBoundedMemory: (kind: BoundedMemoryKind) => Promise<BoundedMemoryFileData>;
  addBoundedMemory: (kind: BoundedMemoryKind, entries: string[] | string) => Promise<MemoryMutationResult>;
  replaceBoundedMemory: (kind: BoundedMemoryKind, entries: string[]) => Promise<MemoryMutationResult>;
  mergeBoundedMemory: (kind: BoundedMemoryKind, indices: number[], merged: string) => Promise<MemoryMutationResult>;
  forgetBoundedMemory: (kind: BoundedMemoryKind, subject: string) => Promise<MemoryMutationResult>;
  getAutoOrganizeStatus?: () => Promise<AutoOrganizeStatus>;
  setAutoOrganizeEnabled?: (enabled: boolean) => Promise<{ ok: boolean; enabled?: boolean; error?: string }>;
}

export type MemoryTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface MemoryPreferencesViewProps {
  /** Optional API overrides (defaults to live /v1/memory/* and /v1/settings endpoints). */
  api?: Partial<MemoryPreferencesApi>;
  /** Optional Sleep-Time consolidation API overrides. */
  consolidationApi?: Partial<MemoryConsolidationApi>;
  /** Optional i18n translator; falls back cleanly to zh/en copy until locale keys are wired. */
  t?: MemoryTranslateFn;
  /** Navigate to the KDNA judgment asset library (keeps preferences distinct from judgment assets). */
  onOpenKdnaLibrary?: () => void;
  /** Optional hook notified after master switch state changes. */
  onMemoryEnabledChange?: (enabled: boolean) => void;
  className?: string;
}

const DEFAULT_CHAR_LIMITS: Record<BoundedMemoryKind, number> = {
  user_profile: 1375,
  agent_notes: 2200,
};

function normalizeBoundedPayload(
  kind: BoundedMemoryKind,
  raw: Record<string, unknown> | null | undefined,
): BoundedMemoryFileData {
  const entries = Array.isArray(raw?.entries)
    ? raw.entries.map((item) => String(item ?? "")).filter((item) => item.trim().length > 0)
    : [];
  const charLimit =
    typeof raw?.char_limit === "number" && raw.char_limit > 0
      ? raw.char_limit
      : DEFAULT_CHAR_LIMITS[kind];
  const chars =
    typeof raw?.chars === "number" && raw.chars >= 0
      ? raw.chars
      : entries.join("\n").length;
  return {
    kind,
    entries,
    entry_count: typeof raw?.entry_count === "number" ? raw.entry_count : entries.length,
    chars,
    char_limit: charLimit,
    remaining: typeof raw?.remaining === "number" ? raw.remaining : Math.max(0, charLimit - chars),
    full: typeof raw?.full === "boolean" ? raw.full : chars >= charLimit,
  };
}

export function createDefaultMemoryPreferencesApi(): MemoryPreferencesApi {
  return {
    async getMemorySettings() {
      const settings = await getSettings();
      return {
        memory_enabled: settings.memory_enabled,
        memory_over_tripwire: settings.memory_over_tripwire,
      };
    },
    setMemoryEnabled,
    getPersonalPreferences: getPersonalMemory,
    savePersonalPreference(statement: string) {
      return savePersonalMemory(statement);
    },
    forgetPersonalPreference: forgetPersonalMemory,
    async getBoundedMemory(kind: BoundedMemoryKind) {
      const raw = await getBoundedMemory(kind);
      return normalizeBoundedPayload(kind, raw as unknown as Record<string, unknown>);
    },
    addBoundedMemory,
    replaceBoundedMemory,
    mergeBoundedMemory,
    forgetBoundedMemory,
    async getAutoOrganizeStatus() {
      const data = await getGrowthStatus();
      const reflection = data.reflection ?? {};
      const gates = data.reflection_gates ?? {};
      return {
        enabled: Boolean(reflection.enabled ?? reflection.config?.enabled),
        every_n_turns: reflection.config?.every_n_turns ?? reflection.every_n_turns,
        budget_blocked: Boolean(gates.budget_blocked),
        proposal_count: Array.isArray(data.proposals) ? data.proposals.length : 0,
      };
    },
    setAutoOrganizeEnabled: setGrowthEnabled,
  };
}

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

function usagePercent(data: BoundedMemoryFileData | null): number {
  if (!data || data.char_limit <= 0) return 0;
  const raw = Math.round((data.chars / data.char_limit) * 100);
  return Math.max(0, Math.min(100, raw));
}

function emptyBounded(kind: BoundedMemoryKind): BoundedMemoryFileData {
  return {
    kind,
    entries: [],
    entry_count: 0,
    chars: 0,
    char_limit: DEFAULT_CHAR_LIMITS[kind],
    remaining: DEFAULT_CHAR_LIMITS[kind],
    full: false,
  };
}

export function MemoryPreferencesView({
  api: apiOverrides,
  consolidationApi,
  t: tProp,
  onOpenKdnaLibrary,
  onMemoryEnabledChange,
  className,
}: MemoryPreferencesViewProps) {
  const { t: i18nT, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");

  const copy = useCallback(
    (key: string, zhText: string, enText: string, vars?: Record<string, string | number>): string => {
      const fallback = interpolate(isEn ? enText : zhText, vars);
      if (tProp) {
        const resolved = tProp(key, { defaultValue: fallback, ...(vars ?? {}) });
        if (typeof resolved === "string" && resolved && resolved !== key) return resolved;
        return fallback;
      }
      if (i18n?.isInitialized && i18n.exists(key)) {
        return String(i18nT(key, vars));
      }
      return fallback;
    },
    [i18n, i18nT, isEn, tProp],
  );

  const client = useMemo<MemoryPreferencesApi>(() => {
    const base = createDefaultMemoryPreferencesApi();
    return { ...base, ...apiOverrides };
  }, [apiOverrides]);

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // Master switch state
  const [memoryEnabled, setMemoryEnabledState] = useState<boolean | null>(null);
  const [overCapacityFlag, setOverCapacityFlag] = useState(false);
  const [settingsReadError, setSettingsReadError] = useState("");
  const [settingsSaveError, setSettingsSaveError] = useState("");
  const [failedMasterTarget, setFailedMasterTarget] = useState<boolean | null>(null);
  const [savingMaster, setSavingMaster] = useState(false);

  // Personal preferences state
  const [preferences, setPreferences] = useState<PersonalPreferenceEntry[]>([]);
  const [personalLoaded, setPersonalLoaded] = useState(false);
  const [personalError, setPersonalError] = useState("");
  const [personalNotice, setPersonalNotice] = useState("");
  const [newPreference, setNewPreference] = useState("");
  const [personalBusy, setPersonalBusy] = useState(false);

  // Two bounded cards state ("About me" + "Assistant working notes")
  const [bounded, setBounded] = useState<Record<BoundedMemoryKind, BoundedMemoryFileData>>({
    user_profile: emptyBounded("user_profile"),
    agent_notes: emptyBounded("agent_notes"),
  });
  const [boundedLoaded, setBoundedLoaded] = useState<Record<BoundedMemoryKind, boolean>>({
    user_profile: false,
    agent_notes: false,
  });
  const [boundedError, setBoundedError] = useState<Record<BoundedMemoryKind, string>>({
    user_profile: "",
    agent_notes: "",
  });
  const [boundedNotice, setBoundedNotice] = useState<Record<BoundedMemoryKind, string>>({
    user_profile: "",
    agent_notes: "",
  });
  const [boundedBusy, setBoundedBusy] = useState<Record<BoundedMemoryKind, boolean>>({
    user_profile: false,
    agent_notes: false,
  });
  const [boundedDraft, setBoundedDraft] = useState<Record<BoundedMemoryKind, string>>({
    user_profile: "",
    agent_notes: "",
  });
  const [editing, setEditing] = useState<{ kind: BoundedMemoryKind; index: number; text: string } | null>(null);
  const [mergeMode, setMergeMode] = useState<Record<BoundedMemoryKind, boolean>>({
    user_profile: false,
    agent_notes: false,
  });
  const [mergePicked, setMergePicked] = useState<Record<BoundedMemoryKind, number[]>>({
    user_profile: [],
    agent_notes: [],
  });
  const [mergeText, setMergeText] = useState<Record<BoundedMemoryKind, string>>({
    user_profile: "",
    agent_notes: "",
  });

  // Auto-organize (collapsible) state
  const [autoOrganize, setAutoOrganize] = useState<AutoOrganizeStatus | null>(null);
  const [autoOrganizeFailed, setAutoOrganizeFailed] = useState(false);
  const [autoOrganizeBusy, setAutoOrganizeBusy] = useState(false);
  const [autoOrganizeNote, setAutoOrganizeNote] = useState("");

  const humanizeError = useCallback(
    (code?: string): string => {
      const normalized = (code || "").toLowerCase();
      if (normalized.includes("memory_full")) {
        return copy(
          "memoryCenter.errorFull",
          "空间已满，请先精简、编辑或合并几条旧记录后再保存。",
          "Space is full. Trim, edit, or merge a few older notes before saving.",
        );
      }
      if (normalized.includes("merge_needs_two")) {
        return copy(
          "memoryCenter.errorMergeNeedsTwo",
          "请至少选择两条记录后再进行合并。",
          "Select at least two notes before merging.",
        );
      }
      if (normalized.includes("disabled")) {
        return copy(
          "memoryCenter.errorDisabled",
          "请先开启顶部的「记住我的偏好与习惯」开关。",
          "Turn on the preference memory switch above first.",
        );
      }
      if (normalized.includes("empty")) {
        return copy(
          "memoryCenter.errorEmpty",
          "请先输入需要记住的内容。",
          "Enter a note before saving.",
        );
      }
      return copy(
        "memoryCenter.errorGeneric",
        "操作未能保存，请稍后重试。",
        "Could not save changes. Please try again.",
      );
    },
    [copy],
  );

  const loadSettings = useCallback(async () => {
    setSettingsReadError("");
    try {
      const snapshot = await client.getMemorySettings();
      if (!alive.current) return;
      setMemoryEnabledState(snapshot.memory_enabled !== false);
      setOverCapacityFlag(snapshot.memory_over_tripwire === true);
    } catch {
      if (!alive.current) return;
      setMemoryEnabledState(null);
      setSettingsReadError(
        copy(
          "memoryCenter.settingsLoadFailed",
          "暂时无法读取记忆开关状态。",
          "Could not load memory switch state.",
        ),
      );
    }
  }, [client, copy]);

  const loadPersonal = useCallback(async () => {
    setPersonalError("");
    try {
      const list = await client.getPersonalPreferences();
      if (!alive.current) return;
      setPreferences(Array.isArray(list) ? list : []);
      setPersonalLoaded(true);
    } catch {
      if (!alive.current) return;
      setPersonalLoaded(true);
      setPersonalError(
        copy(
          "memoryCenter.personalLoadFailed",
          "暂时无法读取你的长期偏好。",
          "Could not load your long-term preferences.",
        ),
      );
    }
  }, [client, copy]);

  const loadBounded = useCallback(
    async (kind: BoundedMemoryKind) => {
      setBoundedError((prev) => ({ ...prev, [kind]: "" }));
      try {
        const raw = await client.getBoundedMemory(kind);
        if (!alive.current) return;
        setBounded((prev) => ({
          ...prev,
          [kind]: normalizeBoundedPayload(kind, raw as unknown as Record<string, unknown>),
        }));
        setBoundedLoaded((prev) => ({ ...prev, [kind]: true }));
      } catch {
        if (!alive.current) return;
        setBoundedLoaded((prev) => ({ ...prev, [kind]: true }));
        setBoundedError((prev) => ({
          ...prev,
          [kind]: copy(
            "memoryCenter.boundedLoadFailed",
            "暂时无法读取这部分记录。",
            "Could not load these notes right now.",
          ),
        }));
      }
    },
    [client, copy],
  );

  const loadAutoOrganize = useCallback(async () => {
    if (!client.getAutoOrganizeStatus) return;
    setAutoOrganizeFailed(false);
    try {
      const status = await client.getAutoOrganizeStatus();
      if (!alive.current) return;
      setAutoOrganize(status);
    } catch {
      if (!alive.current) return;
      setAutoOrganizeFailed(true);
    }
  }, [client]);

  useEffect(() => {
    void loadSettings();
    void loadPersonal();
    void loadBounded("user_profile");
    void loadBounded("agent_notes");
    void loadAutoOrganize();
  }, [loadAutoOrganize, loadBounded, loadPersonal, loadSettings]);

  const handleToggleMaster = async (next: boolean) => {
    setSavingMaster(true);
    setSettingsSaveError("");
    setFailedMasterTarget(null);
    try {
      const res = await client.setMemoryEnabled(next);
      if (!alive.current) return;
      if (res?.ok === false) {
        setSettingsSaveError(humanizeError(res.error));
        setFailedMasterTarget(next);
      } else {
        setMemoryEnabledState(next);
        onMemoryEnabledChange?.(next);
      }
    } catch {
      if (!alive.current) return;
      setSettingsSaveError(humanizeError());
      setFailedMasterTarget(next);
    } finally {
      if (alive.current) setSavingMaster(false);
    }
  };

  const handleAddPreference = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = newPreference.trim();
    if (!trimmed || personalBusy) return;
    setPersonalBusy(true);
    setPersonalError("");
    setPersonalNotice("");
    try {
      const res = await client.savePersonalPreference(trimmed);
      if (!alive.current) return;
      if (!res?.ok) {
        setPersonalError(humanizeError(res?.error));
      } else {
        setNewPreference("");
        setPersonalNotice(
          res.already_present
            ? copy("memoryCenter.alreadySaved", "这条偏好已经在列表里了。", "This preference is already saved.")
            : copy("memoryCenter.saved", "已记住这条偏好。", "Preference saved."),
        );
        await loadPersonal();
      }
    } catch {
      if (!alive.current) return;
      setPersonalError(humanizeError());
    } finally {
      if (alive.current) setPersonalBusy(false);
    }
  };

  const handleForgetPreference = async (entry: PersonalPreferenceEntry) => {
    if (personalBusy) return;
    const subject = entry.one_sentence || entry.full_statement || "";
    if (!subject) return;
    setPersonalBusy(true);
    setPersonalError("");
    setPersonalNotice("");
    try {
      const res = await client.forgetPersonalPreference(subject);
      if (!alive.current) return;
      if (!res?.ok) {
        setPersonalError(humanizeError(res?.error));
      } else {
        setPersonalNotice(copy("memoryCenter.forgotten", "已遗忘这条偏好。", "Preference removed."));
        await loadPersonal();
      }
    } catch {
      if (!alive.current) return;
      setPersonalError(humanizeError());
    } finally {
      if (alive.current) setPersonalBusy(false);
    }
  };

  const handleAddBounded = async (kind: BoundedMemoryKind, event: FormEvent) => {
    event.preventDefault();
    const trimmed = boundedDraft[kind].trim();
    if (!trimmed || boundedBusy[kind]) return;
    setBoundedBusy((prev) => ({ ...prev, [kind]: true }));
    setBoundedError((prev) => ({ ...prev, [kind]: "" }));
    setBoundedNotice((prev) => ({ ...prev, [kind]: "" }));
    try {
      const res = await client.addBoundedMemory(kind, [trimmed]);
      if (!alive.current) return;
      if (!res?.ok) {
        setBoundedError((prev) => ({ ...prev, [kind]: humanizeError(res?.error) }));
      } else {
        setBoundedDraft((prev) => ({ ...prev, [kind]: "" }));
        await loadBounded(kind);
      }
    } catch {
      if (!alive.current) return;
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError() }));
    } finally {
      if (alive.current) setBoundedBusy((prev) => ({ ...prev, [kind]: false }));
    }
  };

  const handleSaveEdit = async (kind: BoundedMemoryKind, index: number) => {
    if (!editing || boundedBusy[kind]) return;
    const trimmed = editing.text.trim();
    if (!trimmed) {
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError("empty") }));
      return;
    }
    const nextEntries = bounded[kind].entries.map((entry, idx) => (idx === index ? trimmed : entry));
    setBoundedBusy((prev) => ({ ...prev, [kind]: true }));
    setBoundedError((prev) => ({ ...prev, [kind]: "" }));
    setBoundedNotice((prev) => ({ ...prev, [kind]: "" }));
    try {
      const res = await client.replaceBoundedMemory(kind, nextEntries);
      if (!alive.current) return;
      if (!res?.ok) {
        setBoundedError((prev) => ({ ...prev, [kind]: humanizeError(res?.error) }));
      } else {
        setEditing(null);
        setBoundedNotice((prev) => ({
          ...prev,
          [kind]: copy("memoryCenter.updated", "已更新这条记录。", "Note updated."),
        }));
        await loadBounded(kind);
      }
    } catch {
      if (!alive.current) return;
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError() }));
    } finally {
      if (alive.current) setBoundedBusy((prev) => ({ ...prev, [kind]: false }));
    }
  };

  const handleForgetBounded = async (kind: BoundedMemoryKind, entry: string) => {
    if (boundedBusy[kind]) return;
    setBoundedBusy((prev) => ({ ...prev, [kind]: true }));
    setBoundedError((prev) => ({ ...prev, [kind]: "" }));
    setBoundedNotice((prev) => ({ ...prev, [kind]: "" }));
    try {
      const res = await client.forgetBoundedMemory(kind, entry);
      if (!alive.current) return;
      if (!res?.ok) {
        setBoundedError((prev) => ({ ...prev, [kind]: humanizeError(res?.error) }));
      } else {
        if (editing && editing.kind === kind) setEditing(null);
        setMergePicked((prev) => ({ ...prev, [kind]: [] }));
        await loadBounded(kind);
      }
    } catch {
      if (!alive.current) return;
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError() }));
    } finally {
      if (alive.current) setBoundedBusy((prev) => ({ ...prev, [kind]: false }));
    }
  };

  const toggleMergeMode = (kind: BoundedMemoryKind) => {
    const nextOpen = !mergeMode[kind];
    setMergeMode((prev) => ({ ...prev, [kind]: nextOpen }));
    setMergePicked((prev) => ({ ...prev, [kind]: [] }));
    setMergeText((prev) => ({ ...prev, [kind]: "" }));
    setBoundedError((prev) => ({ ...prev, [kind]: "" }));
  };

  const togglePickForMerge = (kind: BoundedMemoryKind, zeroBasedIdx: number) => {
    const current = mergePicked[kind];
    const next = current.includes(zeroBasedIdx)
      ? current.filter((item) => item !== zeroBasedIdx)
      : [...current, zeroBasedIdx].sort((a, b) => a - b);
    setMergePicked((prev) => ({ ...prev, [kind]: next }));
    const combined = next
      .map((idx) => bounded[kind].entries[idx])
      .filter(Boolean)
      .join(isEn ? "; " : "；");
    setMergeText((prev) => ({ ...prev, [kind]: combined }));
  };

  const handleMergeSubmit = async (kind: BoundedMemoryKind) => {
    const picked = mergePicked[kind];
    const merged = mergeText[kind].trim();
    if (picked.length < 2) {
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError("merge_needs_two") }));
      return;
    }
    if (!merged) {
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError("empty") }));
      return;
    }
    setBoundedBusy((prev) => ({ ...prev, [kind]: true }));
    setBoundedError((prev) => ({ ...prev, [kind]: "" }));
    setBoundedNotice((prev) => ({ ...prev, [kind]: "" }));
    try {
      // Backend /v1/memory/bounded/{kind}/merge expects 1-based entry indices.
      const oneBasedIndices = picked.map((idx) => idx + 1);
      const res = await client.mergeBoundedMemory(kind, oneBasedIndices, merged);
      if (!alive.current) return;
      if (!res?.ok) {
        setBoundedError((prev) => ({ ...prev, [kind]: humanizeError(res?.error) }));
      } else {
        setMergeMode((prev) => ({ ...prev, [kind]: false }));
        setMergePicked((prev) => ({ ...prev, [kind]: [] }));
        setMergeText((prev) => ({ ...prev, [kind]: "" }));
        setBoundedNotice((prev) => ({
          ...prev,
          [kind]: copy("memoryCenter.merged", "已合并为一条更精简的记录。", "Notes merged into one concise entry."),
        }));
        await loadBounded(kind);
      }
    } catch {
      if (!alive.current) return;
      setBoundedError((prev) => ({ ...prev, [kind]: humanizeError() }));
    } finally {
      if (alive.current) setBoundedBusy((prev) => ({ ...prev, [kind]: false }));
    }
  };

  const handleToggleAutoOrganize = async (next: boolean) => {
    if (!client.setAutoOrganizeEnabled || autoOrganizeBusy) return;
    setAutoOrganizeBusy(true);
    setAutoOrganizeNote("");
    try {
      const res = await client.setAutoOrganizeEnabled(next);
      if (!alive.current) return;
      if (res?.ok === false) {
        setAutoOrganizeNote(humanizeError(res.error));
      } else {
        await loadAutoOrganize();
      }
    } catch {
      if (!alive.current) return;
      setAutoOrganizeNote(humanizeError());
    } finally {
      if (alive.current) setAutoOrganizeBusy(false);
    }
  };

  const profilePct = usagePercent(bounded.user_profile);
  const notesPct = usagePercent(bounded.agent_notes);
  const showOverCapacity = overCapacityFlag || profilePct >= 85 || notesPct >= 85;
  const isMemoryOff = memoryEnabled === false;

  const renderBoundedCard = (kind: BoundedMemoryKind) => {
    const data = bounded[kind];
    const pct = usagePercent(data);
    const isFull = Boolean(data.full) || pct >= 100;
    const isWarm = !isFull && pct >= 80;
    const toneClass = isFull ? "is-full" : isWarm ? "is-warm" : "";
    const inMerge = mergeMode[kind];
    const picked = mergePicked[kind];
    const busy = boundedBusy[kind];
    const loaded = boundedLoaded[kind];

    const title =
      kind === "user_profile"
        ? copy("memoryCenter.aboutMeTitle", "关于我", "About me")
        : copy("memoryCenter.notesTitle", "助手工作笔记", "Assistant working notes");
    const subtitle =
      kind === "user_profile"
        ? copy(
            "memoryCenter.aboutMeSub",
            "关于你的常用背景、风格与长期约束，帮助助手更快进入状态。",
            "Standing background, tone, and constraints about you so the assistant adapts faster.",
          )
        : copy(
            "memoryCenter.notesSub",
            "助手在协作中总结的工作习惯与注意事项，你随时可以修改或删减。",
            "Working notes the assistant gathered while collaborating with you. Edit or trim anytime.",
          );
    const placeholder =
      kind === "user_profile"
        ? copy("memoryCenter.aboutMePlaceholder", "添加一条关于我的背景或习惯…", "Add a note about your background or style…")
        : copy("memoryCenter.notesPlaceholder", "添加一条给助手的工作提醒…", "Add a working note for the assistant…");

    return (
      <section
        key={kind}
        className="mpv-card"
        data-testid={`memory-bounded-${kind}`}
        aria-label={title}
      >
        <div className="mpv-card-head">
          <div>
            <h3 className="mpv-card-title">{title}</h3>
            <p className="mpv-card-sub">{subtitle}</p>
          </div>
          {data.entries.length >= 2 && (
            <button
              type="button"
              className="mpv-btn"
              disabled={busy}
              onClick={() => toggleMergeMode(kind)}
              data-testid={`memory-merge-toggle-${kind}`}
            >
              {inMerge
                ? copy("memoryCenter.mergeCancel", "取消合并", "Cancel merge")
                : copy("memoryCenter.mergeStart", "合并精简", "Merge")}
            </button>
          )}
        </div>

        {/* Soft percentage capacity meter */}
        <div className="mpv-capacity">
          <div className="mpv-capacity-head">
            <span className="mpv-capacity-label">
              {copy("memoryCenter.capacityUsed", "空间占用 {{pct}}%", "{{pct}}% capacity used", { pct })}
            </span>
            {(isFull || isWarm) && (
              <span className={`mpv-capacity-pill ${toneClass}`}>
                {isFull
                  ? copy("memoryCenter.capacityFull", "已满，建议精简或合并", "Full — trim or merge")
                  : copy("memoryCenter.capacityWarm", "即将写满，建议整理", "Nearly full")}
              </span>
            )}
          </div>
          <div
            className="mpv-capacity-track"
            role="progressbar"
            aria-label={copy("memoryCenter.capacityAria", "{{title}}空间占用", "{{title}} capacity", { title })}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={pct}
            data-testid={`memory-capacity-bar-${kind}`}
          >
            <div className={`mpv-capacity-fill ${toneClass}`} style={{ width: `${pct}%` }} />
          </div>
        </div>

        {boundedError[kind] && (
          <div className="mpv-notice mpv-notice-error" role="alert" data-testid={`memory-bounded-error-${kind}`}>
            <span>{boundedError[kind]}</span>
            <button type="button" className="mpv-btn mpv-btn-ghost" onClick={() => void loadBounded(kind)}>
              {copy("memoryCenter.retry", "重试", "Retry")}
            </button>
          </div>
        )}
        {boundedNotice[kind] && (
          <div className="mpv-notice mpv-notice-ok" role="status" data-testid={`memory-bounded-notice-${kind}`}>
            <span>{boundedNotice[kind]}</span>
          </div>
        )}

        {/* Inline add entry */}
        <form className="mpv-add-form" onSubmit={(e) => void handleAddBounded(kind, e)}>
          <input
            type="text"
            className="mpv-input"
            value={boundedDraft[kind]}
            disabled={busy}
            placeholder={placeholder}
            aria-label={placeholder}
            data-testid={`memory-bounded-add-input-${kind}`}
            onChange={(e) => setBoundedDraft((prev) => ({ ...prev, [kind]: e.target.value }))}
          />
          <button
            type="submit"
            className="mpv-btn"
            disabled={busy || boundedDraft[kind].trim() === ""}
            data-testid={`memory-bounded-add-btn-${kind}`}
          >
            {copy("memoryCenter.addNote", "添加", "Add")}
          </button>
        </form>

        {/* Guided merge panel */}
        {inMerge && (
          <div className="mpv-merge-panel" data-testid={`memory-merge-panel-${kind}`}>
            <p className="mpv-merge-hint">
              {copy(
                "memoryCenter.mergeHint",
                "勾选 2 条及以上相似记录，把它们精简合并为一条（已选 {{count}} 条）。",
                "Select 2 or more related notes and combine them into one ({{count}} selected).",
                { count: picked.length },
              )}
            </p>
            {picked.length >= 2 && (
              <>
                <input
                  type="text"
                  className="mpv-input"
                  value={mergeText[kind]}
                  disabled={busy}
                  placeholder={copy("memoryCenter.mergePlaceholder", "输入合并后的精简描述…", "Write the combined note…")}
                  aria-label={copy("memoryCenter.mergeInputAria", "合并后的内容", "Merged note text")}
                  data-testid={`memory-merge-input-${kind}`}
                  onChange={(e) => setMergeText((prev) => ({ ...prev, [kind]: e.target.value }))}
                />
                <div className="mpv-merge-actions">
                  <button
                    type="button"
                    className="mpv-btn mpv-btn-primary"
                    disabled={busy || mergeText[kind].trim() === ""}
                    onClick={() => void handleMergeSubmit(kind)}
                    data-testid={`memory-merge-submit-${kind}`}
                  >
                    {copy("memoryCenter.mergeConfirm", "确认合并", "Confirm merge")}
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {/* Entries list */}
        {!loaded ? (
          <div className="mpv-empty">{copy("memoryCenter.loading", "正在加载…", "Loading…")}</div>
        ) : data.entries.length === 0 ? (
          <div className="mpv-empty" data-testid={`memory-bounded-empty-${kind}`}>
            {copy("memoryCenter.boundedEmpty", "暂时还没有记录，可以手动添加一条。", "No notes yet. You can add one above.")}
          </div>
        ) : (
          <ul className="mpv-list" data-testid={`memory-bounded-list-${kind}`}>
            {data.entries.map((entry, idx) => {
              const isEditingThis = editing?.kind === kind && editing.index === idx;
              const isChecked = picked.includes(idx);
              if (isEditingThis && editing) {
                return (
                  <li key={`${kind}-${idx}`} className="mpv-row mpv-row-editing">
                    <input
                      type="text"
                      className="mpv-input"
                      value={editing.text}
                      disabled={busy}
                      aria-label={copy("memoryCenter.editInputAria", "编辑记录内容", "Edit note text")}
                      data-testid={`memory-edit-input-${kind}-${idx}`}
                      onChange={(e) => setEditing({ kind, index: idx, text: e.target.value })}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                          e.preventDefault();
                          void handleSaveEdit(kind, idx);
                        } else if (e.key === "Escape") {
                          e.preventDefault();
                          setEditing(null);
                        }
                      }}
                    />
                    <div className="mpv-merge-actions">
                      <button
                        type="button"
                        className="mpv-btn"
                        disabled={busy}
                        onClick={() => setEditing(null)}
                        data-testid={`memory-edit-cancel-${kind}-${idx}`}
                      >
                        {copy("memoryCenter.cancel", "取消", "Cancel")}
                      </button>
                      <button
                        type="button"
                        className="mpv-btn mpv-btn-primary"
                        disabled={busy || editing.text.trim() === ""}
                        onClick={() => void handleSaveEdit(kind, idx)}
                        data-testid={`memory-edit-save-${kind}-${idx}`}
                      >
                        {copy("memoryCenter.save", "保存", "Save")}
                      </button>
                    </div>
                  </li>
                );
              }
              return (
                <li key={`${kind}-${idx}`} className="mpv-row" data-testid={`memory-bounded-item-${kind}-${idx}`}>
                  <div className="mpv-row-main">
                    {inMerge && (
                      <input
                        type="checkbox"
                        className="mpv-row-check"
                        checked={isChecked}
                        disabled={busy}
                        aria-label={copy("memoryCenter.selectForMerge", "选择此条参与合并", "Select note to merge")}
                        data-testid={`memory-merge-check-${kind}-${idx}`}
                        onChange={() => togglePickForMerge(kind, idx)}
                      />
                    )}
                    <div className="mpv-row-body">
                      <span className="mpv-row-text">{entry}</span>
                    </div>
                  </div>
                  {!inMerge && (
                    <div className="mpv-row-actions">
                      <button
                        type="button"
                        className="mpv-btn mpv-btn-ghost"
                        disabled={busy}
                        onClick={() => setEditing({ kind, index: idx, text: entry })}
                        data-testid={`memory-edit-${kind}-${idx}`}
                      >
                        {copy("memoryCenter.edit", "编辑", "Edit")}
                      </button>
                      <button
                        type="button"
                        className="mpv-btn mpv-btn-ghost mpv-btn-danger"
                        disabled={busy}
                        onClick={() => void handleForgetBounded(kind, entry)}
                        data-testid={`memory-forget-${kind}-${idx}`}
                      >
                        {copy("memoryCenter.delete", "删除", "Delete")}
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    );
  };

  return (
    <div
      className={className ? `mpv-root ${className}` : "mpv-root"}
      data-testid="memory-preferences-view"
    >
      {/* ① Top master switch card (preserves memory-card & memory-toggle testids) */}
      <section className="mpv-card" data-testid="memory-card">
        <div className="mpv-section-label">
          {copy("memoryCenter.masterTitle", "偏好与记忆", "Preferences & Memory")}
        </div>

        {settingsReadError ? (
          <div className="mpv-notice mpv-notice-error" role="alert" data-testid="memory-card-read-error">
            <span>{settingsReadError}</span>
            <button
              type="button"
              className="mpv-btn mpv-btn-ghost"
              data-testid="memory-card-read-error-retry"
              onClick={() => void loadSettings()}
            >
              {copy("memoryCenter.retry", "重试", "Retry")}
            </button>
          </div>
        ) : memoryEnabled !== null ? (
          <>
            <label className="mpv-master-row">
              <input
                type="checkbox"
                className="mpv-master-checkbox"
                data-testid="memory-toggle"
                disabled={savingMaster}
                checked={memoryEnabled === true}
                onChange={(e) => void handleToggleMaster(e.target.checked)}
              />
              <span className="mpv-master-text">
                <span className="mpv-master-heading">
                  {copy("memoryCenter.masterOn", "记住我的偏好与习惯", "Remember my preferences and habits")}
                </span>
                <span className="mpv-master-help">
                  {copy(
                    "memoryCenter.masterHelp",
                    "让助手跨会话记住你明确表达的协作习惯与长期偏好，随时可查看、编辑或遗忘。关闭后不再读取或写入，已有记录会原样保留。",
                    "Let the assistant remember your stated preferences across sessions. You can review, edit, or remove anything anytime. Turning this off pauses reading and writing while keeping existing notes intact.",
                  )}
                </span>
              </span>
            </label>

            {settingsSaveError && (
              <div className="mpv-notice mpv-notice-error" role="alert" data-testid="memory-card-save-error">
                <span>{settingsSaveError}</span>
                {failedMasterTarget !== null && (
                  <button
                    type="button"
                    className="mpv-btn mpv-btn-ghost"
                    data-testid="memory-card-save-error-retry"
                    onClick={() => void handleToggleMaster(failedMasterTarget)}
                  >
                    {copy("memoryCenter.retry", "重试", "Retry")}
                  </button>
                )}
              </div>
            )}
          </>
        ) : (
          <p className="mpv-empty">
            {copy("memoryCenter.loading", "正在读取已保存的内容…", "Loading saved notes…")}
          </p>
        )}

        {isMemoryOff && (
          <div className="mpv-notice mpv-notice-muted" role="status" data-testid="memory-paused-notice">
            <span>
              {copy(
                "memoryCenter.masterPaused",
                "记忆功能已暂停，重新开启后将恢复使用以下内容。",
                "Memory is paused. Turn it back on anytime to resume using the items below.",
              )}
            </span>
          </div>
        )}

        {showOverCapacity && (
          <div className="mpv-notice mpv-notice-warn" role="status" data-testid="memory-over-capacity-notice">
            <span>
              {copy(
                "memoryCenter.overCapacity",
                "已记住的偏好与记忆已累积较多，建议清理或合并旧条目，帮助助手保持专注与准确。",
                "Your saved preferences and notes are getting full. Consider trimming or merging older items to keep responses focused.",
              )}
            </span>
          </div>
        )}
      </section>

      {/* Sleep-Time 1-minute confirmation card (renders null with zero placeholder when empty) */}
      <MemoryConsolidationCard
        api={consolidationApi}
        disabled={isMemoryOff}
        t={tProp}
        onAccepted={() => {
          void loadPersonal();
          void loadBounded("user_profile");
          void loadBounded("agent_notes");
        }}
      />

      {/* ② Long-term personal preferences list */}
      <section className="mpv-card" data-testid="memory-personal-section">
        <div>
          <h3 className="mpv-card-title">
            {copy("memoryCenter.personalTitle", "我的长期偏好", "My long-term preferences")}
          </h3>
          <p className="mpv-card-sub">
            {copy(
              "memoryCenter.personalSub",
              "你主动告诉助手的回答风格、常用格式与个人习惯，例如「回复先给结论再给细节」。",
              "Your preferred tone, output format, and personal habits — for example, leading with conclusions before details.",
            )}
          </p>
        </div>

        <form className="mpv-add-form" onSubmit={(e) => void handleAddPreference(e)}>
          <input
            type="text"
            className="mpv-input"
            value={newPreference}
            disabled={personalBusy || isMemoryOff}
            placeholder={copy(
              "memoryCenter.personalPlaceholder",
              "输入一条希望助手长期记住的偏好…",
              "Add a preference you want the assistant to remember…",
            )}
            aria-label={copy("memoryCenter.personalInputAria", "新增长期偏好", "New long-term preference")}
            data-testid="memory-personal-input"
            onChange={(e) => setNewPreference(e.target.value)}
          />
          <button
            type="submit"
            className="mpv-btn mpv-btn-primary"
            disabled={personalBusy || isMemoryOff || newPreference.trim() === ""}
            data-testid="memory-personal-add"
          >
            {copy("memoryCenter.personalAdd", "添加偏好", "Add preference")}
          </button>
        </form>

        {personalError && (
          <div className="mpv-notice mpv-notice-error" role="alert" data-testid="memory-personal-error">
            <span>{personalError}</span>
            <button type="button" className="mpv-btn mpv-btn-ghost" onClick={() => void loadPersonal()}>
              {copy("memoryCenter.retry", "重试", "Retry")}
            </button>
          </div>
        )}
        {personalNotice && (
          <div className="mpv-notice mpv-notice-ok" role="status" data-testid="memory-personal-notice">
            <span>{personalNotice}</span>
          </div>
        )}

        {!personalLoaded ? (
          <div className="mpv-empty">{copy("memoryCenter.loading", "正在加载…", "Loading…")}</div>
        ) : preferences.length === 0 ? (
          <div className="mpv-empty" data-testid="memory-personal-empty">
            {copy(
              "memoryCenter.personalEmpty",
              "还没有长期偏好。可以在上方添加，或在对话中点击「记住」。",
              "No long-term preferences yet. Add one above or save from any conversation.",
            )}
          </div>
        ) : (
          <ul className="mpv-list" data-testid="memory-personal-list">
            {preferences.map((item, idx) => {
              const headline = item.one_sentence || item.full_statement || "";
              const detail =
                item.full_statement && item.full_statement !== item.one_sentence
                  ? item.full_statement
                  : "";
              return (
                <li key={`${headline}-${idx}`} className="mpv-row" data-testid={`memory-personal-item-${idx}`}>
                  <div className="mpv-row-body">
                    <span className="mpv-row-text">{headline}</span>
                    {detail && <span className="mpv-row-sub">{detail}</span>}
                  </div>
                  <div className="mpv-row-actions">
                    <button
                      type="button"
                      className="mpv-btn mpv-btn-ghost mpv-btn-danger"
                      disabled={personalBusy}
                      onClick={() => void handleForgetPreference(item)}
                      data-testid={`memory-personal-forget-${idx}`}
                    >
                      {copy("memoryCenter.forget", "遗忘", "Forget")}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* ③ Two bounded memory cards: "About me" & "Assistant working notes" */}
      <div className="mpv-bounded-grid">
        {renderBoundedCard("user_profile")}
        {renderBoundedCard("agent_notes")}
      </div>

      <p className="mpv-disclaimer" data-testid="memory-reference-disclaimer">
        {copy(
          "memoryCenter.referenceDisclaimer",
          "以上记录仅作为助手日常协作的参考，涉及关键修改或重要决定前，仍会以实际文件和你的确认为准。",
          "These notes are a reference layer for collaboration. Before important edits or decisions, the assistant still verifies against actual files and asks you.",
        )}
      </p>

      {/* ④ Collapsible Auto-organize section */}
      <details className="mpv-disclosure" data-testid="memory-auto-organize">
        <summary className="mpv-disclosure-summary">
          <span>{copy("memoryCenter.autoOrganizeTitle", "自动整理", "Auto-organize")}</span>
          <span className="mpv-disclosure-badge">
            {autoOrganize === null
              ? copy("memoryCenter.autoOrganizeUnknown", "按需整理", "Optional")
              : autoOrganize.enabled
                ? copy("memoryCenter.autoOrganizeOn", "已开启", "On")
                : copy("memoryCenter.autoOrganizeOff", "已关闭", "Off")}
          </span>
        </summary>
        <div className="mpv-disclosure-body">
          {autoOrganizeFailed ? (
            <div className="mpv-notice mpv-notice-muted">
              <span>
                {copy(
                  "memoryCenter.autoOrganizeLoadFailed",
                  "暂时无法读取自动整理状态。",
                  "Could not read auto-organize status.",
                )}
              </span>
              <button type="button" className="mpv-btn mpv-btn-ghost" onClick={() => void loadAutoOrganize()}>
                {copy("memoryCenter.retry", "重试", "Retry")}
              </button>
            </div>
          ) : (
            <div className="mpv-toggle-row">
              <div>
                <div className="mpv-master-heading">
                  {copy(
                    "memoryCenter.autoOrganizeSwitch",
                    "任务结束后自动整理值得记住的经验",
                    "Automatically summarize useful takeaways after tasks finish",
                  )}
                </div>
                <div className="mpv-master-help">
                  {copy(
                    "memoryCenter.autoOrganizeHelp",
                    "仅在空闲时静默梳理协作中的有效经验，随时可以在上方卡片中查看、修改或删除。",
                    "Quietly distills reusable takeaways while idle. You can review, edit, or delete them above anytime.",
                  )}
                </div>
                {autoOrganize?.budget_blocked && (
                  <div className="mpv-master-help">
                    {copy(
                      "memoryCenter.autoOrganizePausedBudget",
                      "当前用量接近上限，自动整理已暂时跳过。",
                      "Auto-organize is temporarily paused due to the current usage limit.",
                    )}
                  </div>
                )}
              </div>
              <div data-testid="memory-auto-organize-toggle">
                <Toggle
                  checked={Boolean(autoOrganize?.enabled)}
                  disabled={autoOrganizeBusy || !client.setAutoOrganizeEnabled}
                  title={copy(
                    "memoryCenter.autoOrganizeSwitch",
                    "任务结束后自动整理值得记住的经验",
                    "Automatically summarize useful takeaways after tasks finish",
                  )}
                  onChange={(next) => void handleToggleAutoOrganize(next)}
                />
              </div>
            </div>
          )}
          {autoOrganizeNote && (
            <div className="mpv-notice mpv-notice-error" role="alert">
              <span>{autoOrganizeNote}</span>
            </div>
          )}
        </div>
      </details>

      {/* Clear boundary card pointing to KDNA judgment asset library */}
      <section className="mpv-boundary" data-testid="memory-kdna-boundary">
        <div className="mpv-boundary-copy">
          <h3 className="mpv-boundary-title">
            {copy(
              "memoryCenter.kdnaBoundaryTitle",
              "需要严格执行的专业判断标准？",
              "Looking for strict domain judgment standards?",
            )}
          </h3>
          <p className="mpv-boundary-desc">
            {copy(
              "memoryCenter.kdnaBoundaryDesc",
              "偏好与记忆用于记住你的沟通风格与日常参考；涉及专业审查口径、可复用规范与团队判断资产，请在 KDNA 判断资产库中管理。",
              "Preferences & memory capture your communication style and everyday context. For reusable domain standards and formal review criteria, manage them in the KDNA judgment asset library.",
            )}
          </p>
        </div>
        {onOpenKdnaLibrary && (
          <button
            type="button"
            className="mpv-btn"
            onClick={onOpenKdnaLibrary}
            data-testid="memory-open-kdna-library"
          >
            <Icon name="diamond" size={14} />
            <span>{copy("memoryCenter.openKdnaLibrary", "前往 KDNA 判断资产库", "Open KDNA judgment library")}</span>
          </button>
        )}
      </section>
    </div>
  );
}
