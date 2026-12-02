// 阶段 17m / B2 (R15) — the ONE place a fact row is derived.
//
// 17m made the floating card and the panel's docked head read one *provider* (`useHudFacts`).
// B2 (Owner R15) adds a second *renderer* of the same facts: the standing head in the top strip
// ("待审 / 在跑 / 变更", readable without opening anything). Two renderers that each spelled out
// their own label and value would be exactly the drift 17m's arrow was aimed at — "the card says
// 3 running while the strip says 2".
//
// So the derivation moved here: label, value, tone and the "cannot read this" rule are produced
// ONCE, and both surfaces render whatever this returns. A renderer that re-derives a fact (a
// second `t("hud.pendingValue")`, a `.length` on raw api rows) is the regression to catch, and
// `B2_FACTS.md` / the tests pin that this module stays the only such place.

import type { HudFactRow, HudFacts } from "./hudFacts";

/** The i18n `t` we depend on: a key plus optional interpolation, returning a string. */
export type Translate = (key: string, options?: Record<string, unknown>) => string;

const pad = (n: number) => String(n).padStart(2, "0");

/** `next_run` is epoch seconds (the automation store's own unit) — render a WALL-CLOCK time.
 *  Pinned to hh:mm so a screenshot or a check can assert the shape without pinning a clock. */
export function formatNextRun(epochSeconds: number | null): string {
  if (epochSeconds === null) return "";
  const d = new Date(epochSeconds * 1000);
  if (Number.isNaN(d.getTime())) return "";
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export interface HudRowGroups {
  running: HudFactRow[];
  environment: HudFactRow[];
  attention: HudFactRow[];
  sources: HudFactRow[];
  /** How many sources answered "I could not read this" — the card's honest footer. */
  unreadCount: number;
}

/**
 * The facts the standing head (top strip) repeats, in the order it states them.
 *
 * R15 named them 待审 / 在跑 / 变更. The HUD's own rows for those three are `pending`,
 * `background` and `changes`; the ids (not the words) are what this pins, because the words are
 * the card's and must stay the card's — the strip renders the SAME row objects.
 */
export const STANDING_FACT_IDS = ["pending", "background", "changes"] as const;

/** Look a fact up by id across the groups, so a renderer never has to re-derive one. */
export function factById(groups: HudRowGroups, id: string): HudFactRow | undefined {
  const all = [...groups.attention, ...groups.running, ...groups.environment, ...groups.sources];
  return all.find((row) => row.id === id);
}

export function buildHudRows(facts: HudFacts, t: Translate): HudRowGroups {
  const { subagents, background, automations, environment, attention, sources } = facts;
  // 阶段 17m 对抗审计 R5-a: 一个源读不到，**只有它自己那一行**说"读不到"。其余各行照常，
  // 卡片也绝不因此停在零。下面每个 `t("hud.unreadable")` 就是那条规则的落点。
  const unreadable = () => t("hud.unreadable");
  const unreadCount = [
    subagents.ok,
    background.ok,
    automations.ok,
    environment.ok,
    attention.inbox.ok,
    attention.tasks.ok,
    sources.channels.ok,
    sources.connectors.ok,
    sources.engines.ok,
    sources.mcp.ok,
  ].filter((ok) => !ok).length;

  const running: HudFactRow[] = [
    // **HUD 去重 · C2（Owner 口径 #3，2026-09-27）**：子代理这件事**只有一个家＝内容区本轮行**
    // （`TurnProgress` 的 `progress.subagents`）。所以：
    //   · **读得到 ⇒ HUD 不出这一行**（事实的家在内容区）；
    //   · **读不到 ⇒ 仍出一行「读取失败」**——这是 HUD 既有的**"坏源隔离"契约**（每条源都要能被看见
    //     "读不到"）；**去掉的是重复的事实，不是源的可见性**。零新文案（沿用它自己那行与既有词条）。
    ...(subagents.ok ? [] : [{
      id: "subagents",
      label: t("hud.subagents"),
      value: unreadable(),
      tone: "quiet" as const,
    }]),
    {
      id: "background",
      // 对抗审计 R5-d: 登记表是进程级的，所以这一行**必须说清范围**——它只数属于本会话的任务。
      label: t("hud.backgroundScope"),
      value: !background.ok
        ? unreadable()
        : background.value.running > 0
          ? t("hud.backgroundRunning", { count: background.value.running })
          : t("hud.backgroundIdle"),
      // 有活动任务却不属于任何会话时**说出来**，而不是悄悄丢掉或记到本会话头上。
      detail:
        background.ok && background.value.unscoped > 0
          ? t("hud.backgroundUnscoped", { count: background.value.unscoped })
          : undefined,
      tone: background.ok && background.value.running > 0 ? "normal" : "quiet",
    },
    {
      id: "automation",
      label: t("hud.automation"),
      value: !automations.ok
        ? unreadable()
        : automations.value.enabled === 0
          ? t("hud.automationNone")
          : automations.value.nextRun !== null
            ? t("hud.automationNext", { time: formatNextRun(automations.value.nextRun) })
            : t("hud.automationNoTime"),
      detail: (automations.ok && automations.value.nextTitle) || undefined,
      tone: "quiet",
    },
  ];

  const env = environment.value;
  // `available:false` 是**服务端的明确回答**（例：本会话没绑定空间），不是"这不是 git 仓库"。
  // 对抗审计 R5-a 第三形态：旧版把它渲染成一个肯定判断（"launch-note · not a git repo"）。
  const envKnown = environment.ok && env.available;
  const branchLabel = env.detached ? t("hud.detached") : (env.branch ?? t("hud.noRepo"));
  const envRows: HudFactRow[] = [
    {
      id: "workspace",
      label: t("hud.workspace"),
      // 工作区 + 分支 are ONE fact in the design's list, so they are ONE row's value.
      value: !environment.ok
        ? unreadable()
        : !env.available
          ? t("hud.envUnknown")
          : env.workspaceName
            ? `${env.workspaceName} · ${branchLabel}`
            : t("hud.envUnknown"),
      detail: envKnown ? env.workspace || undefined : undefined,
      tone: !environment.ok || !env.available ? "quiet" : "normal",
    },
    {
      id: "changes",
      label: t("hud.changes"),
      value: !environment.ok
        ? unreadable()
        : !env.available
          ? t("hud.envUnknown")
          : env.is_repo
            ? t("hud.changesValue", {
                added: env.insertions ?? 0,
                removed: env.deletions ?? 0,
              }) +
              (env.untracked ? t("hud.changesUntracked", { count: env.untracked }) : "")
            : t("hud.changesNotRepo"),
      tone: envKnown && (env.changed ?? 0) > 0 ? "normal" : "quiet",
    },
    {
      id: "remote",
      label: t("hud.remote"),
      value: !environment.ok
        ? unreadable()
        : !env.available
          ? t("hud.envUnknown")
          : env.upstream
            ? t("hud.remoteDelta", { ahead: env.ahead ?? 0, behind: env.behind ?? 0 })
            : t("hud.remoteNone"),
      detail: envKnown ? env.upstream ?? undefined : undefined,
      tone: "quiet",
    },
  ];

  const attentionRows: HudFactRow[] = [
    {
      id: "pending",
      // 对抗审计 R5-b: 口径写进标签里（**全部会话**），并与侧栏徽标（本会话）区分开。
      // 停靠头与顶栏常驻头用**同一行对象**，所以两处逐字同措辞。
      label: t("hud.pendingScope"),
      value: !attention.inbox.ok
        ? unreadable()
        : t("hud.pendingValue", { count: attention.inbox.value }),
      tone: attention.inbox.ok && attention.inbox.value > 0 ? "warn" : "quiet",
    },
    {
      id: "queued",
      label: t("hud.queued"),
      value: !attention.tasks.ok
        ? unreadable()
        : t("hud.queuedValue", { count: attention.tasks.value.queued }),
      tone: attention.tasks.ok && attention.tasks.value.queued > 0 ? "warn" : "quiet",
    },
    {
      id: "failed",
      label: t("hud.failed"),
      value: !attention.tasks.ok
        ? unreadable()
        : t("hud.failedValue", { count: attention.tasks.value.failed }),
      tone: attention.tasks.ok && attention.tasks.value.failed > 0 ? "warn" : "quiet",
    },
  ];

  const sourceRows: HudFactRow[] = [
    {
      id: "channels",
      label: t("hud.channels"),
      value: !sources.channels.ok
        ? unreadable()
        : t("hud.connected", { count: sources.channels.value }),
      tone: "quiet",
    },
    {
      id: "connectors",
      label: t("hud.connectors"),
      value: !sources.connectors.ok
        ? unreadable()
        : t("hud.connected", { count: sources.connectors.value }),
      tone: "quiet",
    },
    {
      id: "engines",
      label: t("hud.engines"),
      value: !sources.engines.ok
        ? unreadable()
        : t("hud.enginesValue", {
            ready: sources.engines.value.present,
            mounted: sources.engines.value.mounted,
          }),
      tone: "quiet",
    },
    {
      id: "mcp",
      label: t("hud.mcp"),
      value: !sources.mcp.ok ? unreadable() : t("hud.connected", { count: sources.mcp.value }),
      tone: "quiet",
    },
  ];

  return {
    running,
    environment: envRows,
    attention: attentionRows,
    sources: sourceRows,
    unreadCount,
  };
}
