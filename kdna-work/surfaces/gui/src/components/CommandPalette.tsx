import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TurnCheckpoint } from "../api/turnCheckpoints";
import { baseName } from "../paths";
import type { SessionInfo } from "../types";
import { Icon, type IconName } from "./Icon";
import "./CommandPalette.css";

export type WorkspaceAutonomyMode = "discuss" | "plan" | "interactive" | "auto";

export interface CommandPaletteProject {
  id: string;
  title: string;
  workspace?: string;
}

export interface CommandPaletteItem {
  id: string;
  group: "actions" | "switch" | "autonomy" | "settings";
  label: string;
  subtitle?: string;
  keywords?: string[];
  icon: IconName;
  shortcut?: string;
  badge?: string;
  badgeTone?: "default" | "ok";
  disabled?: boolean;
  onSelect: () => void;
}

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  /** Recent/active sessions that can be switched to immediately. */
  sessions?: SessionInfo[];
  currentSessionId?: string;
  onSelectSession?: (sessionId: string, workspace: string, agent: string) => void;
  /** Projects that can be switched to immediately. */
  projects?: CommandPaletteProject[];
  currentProjectId?: string;
  onSelectProject?: (projectId: string) => void;
  /** Core quick actions. */
  onNewTask?: () => void;
  onQuickCapture?: () => void;
  onAttachJudgment?: () => void;
  onOpenBrowser?: () => void;
  workspacePath?: string;
  onOpenWorkspace?: () => void;
  /** Turn checkpoint rewind quick action. */
  latestCheckpoint?: TurnCheckpoint | null;
  onRewindLatestTurn?: (checkpoint: TurnCheckpoint) => void;
  /** Workspace safety / autonomy mode switcher (PermissionEngine modes). */
  autonomyMode?: WorkspaceAutonomyMode;
  onChangeAutonomyMode?: (mode: WorkspaceAutonomyMode) => void;
  /** Open app settings & preferences/memory. */
  onOpenSettings?: () => void;
  onOpenMemory?: () => void;
  /** Folded advanced tools reachable by search in CommandPalette. */
  onOpenAssistant?: () => void;
  onOpenGoals?: () => void;
  onOpenEmployees?: () => void;
  onOpenAudit?: () => void;
  onOpenKdnaDomains?: () => void;
  onOpenKdnaInsights?: () => void;
  /** Optional extra commands supplied by the host shell. */
  extraCommands?: CommandPaletteItem[];
}

/**
 * Global ⌘K / Ctrl+K listener for App.tsx wiring.
 * Ignores active IME composition so CJK input is never interrupted.
 */
export function useCommandPaletteShortcut(onToggle: () => void, enabled = true) {
  useEffect(() => {
    if (!enabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      const key = event.key.toLowerCase();
      if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && key === "k") {
        event.preventDefault();
        onToggle();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onToggle, enabled]);
}

/** Fuzzy score: 0 means no match; higher score ranks earlier within the same group. */
export function fuzzyScore(query: string, haystack: string): number {
  const q = query.trim().toLowerCase();
  if (!q) return 1;
  const target = haystack.toLowerCase();
  const tokens = q.split(/\s+/).filter(Boolean);
  let total = 0;
  for (const token of tokens) {
    const direct = target.indexOf(token);
    if (direct !== -1) {
      total += direct === 0 ? 120 : 80 - Math.min(direct, 40);
      continue;
    }
    // Subsequence match (e.g. "rwnd" -> "rewind", "开置" -> "打开设置")
    let ti = 0;
    let streak = 0;
    let score = 0;
    for (let qi = 0; qi < token.length; qi += 1) {
      const idx = target.indexOf(token[qi], ti);
      if (idx === -1) return 0;
      streak = idx === ti ? streak + 1 : 1;
      score += 8 + streak * 4;
      ti = idx + 1;
    }
    total += score;
  }
  return total;
}

const GROUP_ORDER: CommandPaletteItem["group"][] = ["actions", "switch", "autonomy", "settings"];

export function CommandPalette({
  open,
  onClose,
  sessions = [],
  currentSessionId = "",
  onSelectSession,
  projects = [],
  currentProjectId = "",
  onSelectProject,
  onNewTask,
  onQuickCapture,
  onAttachJudgment,
  onOpenBrowser,
  workspacePath = "",
  onOpenWorkspace,
  latestCheckpoint = null,
  onRewindLatestTurn,
  autonomyMode,
  onChangeAutonomyMode,
  onOpenSettings,
  onOpenMemory,
  onOpenAssistant,
  onOpenGoals,
  onOpenEmployees,
  onOpenAudit,
  onOpenKdnaDomains,
  onOpenKdnaInsights,
  extraCommands = [],
}: CommandPaletteProps) {
  const { t, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");
  const L = (zhText: string, enText: string) => (isEn ? enText : zhText);

  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    inputRef.current?.focus();
  }, [open]);

  const groupLabels: Record<CommandPaletteItem["group"], string> = useMemo(
    () => ({
      actions: L("快速行动", "Quick Actions"),
      switch: L("切换任务与项目", "Switch Task or Project"),
      autonomy: L("工作区安全自主档", "Workspace Autonomy Mode"),
      settings: L("导航与设置", "Settings & Preferences"),
    }),
    [isEn],
  );

  const allItems = useMemo<CommandPaletteItem[]>(() => {
    const items: CommandPaletteItem[] = [];

    if (onQuickCapture) {
      items.push({
        id: "action:quick-capture",
        group: "actions",
        label: t("shell.quickAsk"),
        subtitle: t("shell.quickAskSub"),
        keywords: ["quick", "ask", "capture", "note", "preference", "快速", "提问", "捕获", "偏好"],
        icon: "sparkle",
        shortcut: "⌘⇧Space",
        onSelect: onQuickCapture,
      });
    }

    if (onNewTask) {
      items.push({
        id: "action:new-task",
        group: "actions",
        label: L("新建任务", "New task"),
        subtitle: L("开启一个干净的新任务会话", "Start a fresh task conversation"),
        keywords: ["new", "task", "session", "新建", "任务", "会话"],
        icon: "plus",
        shortcut: "⌘N",
        onSelect: onNewTask,
      });
    }

    if (onOpenBrowser) {
      items.push({
        id: "action:open-browser",
        group: "actions",
        label: t("shell.openBrowserRail"),
        subtitle: t("rail.browserWhat"),
        keywords: ["browser", "web", "takeover", "浏览器", "接管", "网页"],
        icon: "globe",
        onSelect: onOpenBrowser,
      });
    }

    if (onAttachJudgment) {
      items.push({
        id: "action:attach-judgment",
        group: "actions",
        label: L("附加判断资产", "Attach judgment asset"),
        subtitle: L("挂载 .kdna 判断资产，按明确原则执行当前任务", "Attach a .kdna judgment asset for this task"),
        keywords: ["kdna", "judgment", "asset", "attach", "判断", "资产", "挂载", "附加"],
        icon: "logo",
        onSelect: onAttachJudgment,
      });
    }

    if (onOpenWorkspace) {
      items.push({
        id: "action:open-workspace",
        group: "actions",
        label: L("打开工作目录", "Open workspace folder"),
        subtitle: workspacePath
          ? baseName(workspacePath)
          : L("在访达中打开或选择当前工作目录", "Reveal or choose the active workspace folder"),
        keywords: ["workspace", "folder", "dir", "open", "目录", "文件夹", "工作区"],
        icon: "folder",
        onSelect: onOpenWorkspace,
      });
    }

    if (onRewindLatestTurn) {
      const hasCheckpoint = Boolean(latestCheckpoint && latestCheckpoint.file_count > 0);
      items.push({
        id: "action:rewind-latest-turn",
        group: "actions",
        label: L("回退最近一轮文件变更", "Rewind latest turn file changes"),
        subtitle:
          hasCheckpoint && latestCheckpoint
            ? L(
                `第 ${latestCheckpoint.turn_index} 轮 · ${latestCheckpoint.file_count} 个文件改动（先预览，自动留存反向保护快照）`,
                `Turn ${latestCheckpoint.turn_index} · ${latestCheckpoint.file_count} file(s) (preview first with safety backup)`,
              )
            : L("当前会话暂无可回退的轮次文件快照", "No turn file checkpoints available in this session yet"),
        keywords: ["rewind", "undo", "checkpoint", "rollback", "回退", "撤回", "撤销", "检查点", "恢复"],
        icon: "restore",
        badge:
          hasCheckpoint && latestCheckpoint
            ? L(`${latestCheckpoint.file_count} 个文件`, `${latestCheckpoint.file_count} files`)
            : undefined,
        disabled: !hasCheckpoint,
        onSelect: () => {
          if (latestCheckpoint) onRewindLatestTurn(latestCheckpoint);
        },
      });
    }

    // Projects
    if (onSelectProject) {
      for (const project of projects) {
        const active = project.id === currentProjectId;
        items.push({
          id: `project:${project.id}`,
          group: "switch",
          label: project.title,
          subtitle: project.workspace
            ? `${L("项目", "Project")} · ${baseName(project.workspace)}`
            : L("项目", "Project"),
          keywords: ["project", "项目", project.title, project.workspace || ""],
          icon: "folderPlus",
          badge: active ? L("当前", "Active") : L("项目", "Project"),
          badgeTone: active ? "ok" : "default",
          onSelect: () => onSelectProject(project.id),
        });
      }
    }

    // Sessions (skip internal __ sessions and archived ones)
    if (onSelectSession) {
      const visibleSessions = sessions
        .filter((s) => !s.session_id.startsWith("__") && !s.archived)
        .slice(0, 12);
      for (const s of visibleSessions) {
        const active = s.session_id === currentSessionId;
        const title = (s.title || "").trim() || L("未命名任务", "Untitled task");
        items.push({
          id: `session:${s.session_id}`,
          group: "switch",
          label: title,
          subtitle: s.workspace ? baseName(s.workspace) : L("任务会话", "Task session"),
          keywords: ["session", "task", "chat", "任务", "会话", title, s.workspace || ""],
          icon: "chat",
          badge: active ? L("当前", "Active") : undefined,
          badgeTone: active ? "ok" : "default",
          onSelect: () => onSelectSession(s.session_id, s.workspace, s.agent),
        });
      }
    }

    // Workspace safety autonomy modes
    if (onChangeAutonomyMode) {
      const modes: Array<{
        mode: WorkspaceAutonomyMode;
        label: string;
        subtitle: string;
        keywords: string[];
      }> = [
        {
          mode: "discuss",
          label: L("只讨论，不改动文件", "Discuss only (no file writes)"),
          subtitle: L("最高保守档：只分析与建议，不执行写入或命令", "Analysis and suggestions only; blocks file edits"),
          keywords: ["discuss", "readonly", "safe", "只读", "讨论", "安全", "自主"],
        },
        {
          mode: "plan",
          label: L("先列计划，确认后再动手", "Plan first before acting"),
          subtitle: L("先给出执行方案，等你确认再改文件", "Drafts an explicit plan before applying changes"),
          keywords: ["plan", "计划", "安全", "自主", "模式"],
        },
        {
          mode: "interactive",
          label: L("修改前逐项确认", "Confirm edits step by step"),
          subtitle: L("默认均衡档：写入与高风险动作前先征求你确认", "Balanced default: asks before edits and risky actions"),
          keywords: ["interactive", "confirm", "ask", "确认", "均衡", "安全", "自主"],
        },
        {
          mode: "auto",
          label: L("工作区内自动执行", "Auto-run inside workspace"),
          subtitle: L("高效自主档：工作区内自动读写，批量删除与越界仍强门禁", "Fast mode inside workspace; bulk deletes and boundaries stay gated"),
          keywords: ["auto", "autonomous", "自动", "自主", "安全", "权限"],
        },
      ];
      for (const entry of modes) {
        const active = autonomyMode === entry.mode;
        items.push({
          id: `autonomy:${entry.mode}`,
          group: "autonomy",
          label: entry.label,
          subtitle: entry.subtitle,
          keywords: entry.keywords,
          icon: "shield",
          badge: active ? L("✓ 当前档", "✓ Active") : undefined,
          badgeTone: active ? "ok" : "default",
          onSelect: () => onChangeAutonomyMode(entry.mode),
        });
      }
    }

    if (onOpenMemory) {
      items.push({
        id: "settings:memory",
        group: "settings",
        label: t("shell.settingsMemory"),
        subtitle: t("shell.settingsMemorySub"),
        keywords: ["memory", "preferences", "notes", "about", "偏好", "记忆", "习惯", "笔记"],
        icon: "sparkle",
        onSelect: onOpenMemory,
      });
    }

    if (onOpenSettings) {
      items.push({
        id: "settings:open",
        group: "settings",
        label: L("打开设置", "Open settings"),
        subtitle: L("模型配置、工作区权限、文件恢复与外观偏好", "Models, workspace access, recovery and appearance"),
        keywords: ["settings", "preferences", "config", "models", "设置", "偏好", "模型", "恢复"],
        icon: "gear",
        shortcut: "⌘,",
        onSelect: onOpenSettings,
      });
    }

    if (onOpenAssistant) {
      items.push({
        id: "tool:super-assistant",
        group: "settings",
        label: t("superAssistant.role"),
        subtitle: t("shell.moreTools"),
        keywords: ["assistant", "super", "超级助手", "助手", "更多工具"],
        icon: "sparkle",
        onSelect: onOpenAssistant,
      });
    }

    if (onOpenGoals) {
      items.push({
        id: "tool:goals",
        group: "settings",
        label: t("shell.goals"),
        subtitle: t("shell.moreTools"),
        keywords: ["goals", "goal", "目标", "更多工具"],
        icon: "branch",
        onSelect: onOpenGoals,
      });
    }

    if (onOpenEmployees) {
      items.push({
        id: "tool:employees",
        group: "settings",
        label: t("shell.employees"),
        subtitle: t("shell.moreTools"),
        keywords: ["employees", "roster", "team", "员工", "名册", "更多工具"],
        icon: "wrench",
        onSelect: onOpenEmployees,
      });
    }

    if (onOpenAudit) {
      items.push({
        id: "tool:audit",
        group: "settings",
        label: t("shell.activity"),
        subtitle: t("shell.moreTools"),
        keywords: ["audit", "activity", "log", "活动", "审计", "更多工具"],
        icon: "audit",
        onSelect: onOpenAudit,
      });
    }

    if (onOpenKdnaDomains) {
      items.push({
        id: "tool:kdna-domains",
        group: "settings",
        label: t("kdnaStudio.domains"),
        subtitle: t("kdnaSpace.moreTools"),
        keywords: ["kdna", "domains", "领域", "判断"],
        icon: "branch",
        onSelect: onOpenKdnaDomains,
      });
    }

    if (onOpenKdnaInsights) {
      items.push({
        id: "tool:kdna-insights",
        group: "settings",
        label: t("kdnaStudio.insights"),
        subtitle: t("kdnaSpace.moreTools"),
        keywords: ["kdna", "insights", "洞察", "判断"],
        icon: "sparkle",
        onSelect: onOpenKdnaInsights,
      });
    }

    if (extraCommands.length > 0) {
      items.push(...extraCommands);
    }

    return items;
  }, [
    isEn,
    t,
    onQuickCapture,
    onNewTask,
    onOpenBrowser,
    onAttachJudgment,
    onOpenWorkspace,
    workspacePath,
    onRewindLatestTurn,
    latestCheckpoint,
    projects,
    currentProjectId,
    onSelectProject,
    sessions,
    currentSessionId,
    onSelectSession,
    autonomyMode,
    onChangeAutonomyMode,
    onOpenMemory,
    onOpenSettings,
    onOpenAssistant,
    onOpenGoals,
    onOpenEmployees,
    onOpenAudit,
    onOpenKdnaDomains,
    onOpenKdnaInsights,
    extraCommands,
  ]);

  const grouped = useMemo(() => {
    const q = query.trim();
    const sections: Array<{ group: CommandPaletteItem["group"]; label: string; items: CommandPaletteItem[] }> = [];
    for (const group of GROUP_ORDER) {
      const groupTitle = groupLabels[group];
      const candidates = allItems
        .filter((item) => item.group === group)
        .map((item) => {
          const text = [item.label, item.subtitle || "", groupTitle, ...(item.keywords || [])].join(" ");
          return { item, score: fuzzyScore(q, text) };
        })
        .filter((entry) => entry.score > 0);
      if (q) candidates.sort((a, b) => b.score - a.score);
      if (candidates.length > 0) {
        sections.push({ group, label: groupTitle, items: candidates.map((c) => c.item) });
      }
    }
    return sections;
  }, [allItems, groupLabels, query]);

  const flatItems = useMemo(() => grouped.flatMap((section) => section.items), [grouped]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query, open]);

  useEffect(() => {
    const node = rowRefs.current[activeIndex];
    if (node && typeof node.scrollIntoView === "function") {
      node.scrollIntoView({ block: "nearest" });
    }
  }, [activeIndex]);

  if (!open) return null;

  const executeItem = (item?: CommandPaletteItem) => {
    if (!item || item.disabled) return;
    onClose();
    item.onSelect();
  };

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (flatItems.length === 0) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((idx) => (idx + 1) % flatItems.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((idx) => (idx - 1 + flatItems.length) % flatItems.length);
    } else if (event.key === "Home") {
      event.preventDefault();
      setActiveIndex(0);
    } else if (event.key === "End") {
      event.preventDefault();
      setActiveIndex(flatItems.length - 1);
    } else if (event.key === "Enter") {
      event.preventDefault();
      executeItem(flatItems[activeIndex]);
    }
  };

  const dialogLabel = L("命令面板", "Command palette");
  const placeholderText = L("输入命令、任务或项目名…", "Type a command, task, or project…");
  let runningIndex = 0;

  return (
    <div
      className="cmdp-root"
      data-testid="command-palette"
      onKeyDown={handleKeyDown}
    >
      <div
        className="cmdp-scrim"
        data-testid="command-palette-scrim"
        onClick={onClose}
      />
      <div
        className="cmdp-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={dialogLabel}
      >
        <div className="cmdp-search">
          <Icon name="search" size={16} className="cmdp-search-icon" />
          <input
            ref={inputRef}
            type="text"
            className="cmdp-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={placeholderText}
            aria-label={placeholderText}
            data-testid="command-palette-input"
          />
          <kbd className="cmdp-kbd">Esc</kbd>
        </div>

        <div className="cmdp-list" role="listbox" aria-label={dialogLabel} data-testid="command-palette-list">
          {grouped.length === 0 ? (
            <div className="cmdp-empty" data-testid="command-palette-empty">
              {L("没有匹配的命令或任务", "No matching commands or tasks")}
            </div>
          ) : (
            grouped.map((section) => (
              <div
                key={section.group}
                className="cmdp-group"
                data-testid={`command-palette-group-${section.group}`}
              >
                <div className="cmdp-group-label">{section.label}</div>
                {section.items.map((item) => {
                  const idx = runningIndex++;
                  const isActive = idx === activeIndex;
                  return (
                    <button
                      key={item.id}
                      ref={(el) => {
                        rowRefs.current[idx] = el;
                      }}
                      type="button"
                      role="option"
                      aria-selected={isActive}
                      disabled={item.disabled}
                      className={`cmdp-row${isActive ? " is-active" : ""}`}
                      data-testid={`cmdp-item-${item.id}`}
                      onMouseEnter={() => setActiveIndex(idx)}
                      onClick={() => executeItem(item)}
                    >
                      <span className="cmdp-row-icon">
                        <Icon name={item.icon} size={15} />
                      </span>
                      <span className="cmdp-row-body">
                        <span className="cmdp-row-title">{item.label}</span>
                        {item.subtitle ? <span className="cmdp-row-sub">{item.subtitle}</span> : null}
                      </span>
                      {item.badge ? (
                        <span className={`cmdp-row-badge${item.badgeTone === "ok" ? " is-ok" : ""}`}>
                          {item.badge}
                        </span>
                      ) : null}
                      {item.shortcut ? <kbd className="cmdp-kbd">{item.shortcut}</kbd> : null}
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <div className="cmdp-footer">
          <span className="cmdp-footer-hints">
            <span className="cmdp-footer-hint">
              <kbd className="cmdp-kbd">↑↓</kbd>
              <span>{L("选择", "Navigate")}</span>
            </span>
            <span className="cmdp-footer-hint">
              <kbd className="cmdp-kbd">↵</kbd>
              <span>{L("执行", "Run")}</span>
            </span>
            <span className="cmdp-footer-hint">
              <kbd className="cmdp-kbd">⌘K</kbd>
              <span>{L("呼出/关闭", "Toggle")}</span>
            </span>
          </span>
          <span>
            {L(`${flatItems.length} 项可用`, `${flatItems.length} available`)}
          </span>
        </div>
      </div>
    </div>
  );
}
