import { useEffect, useRef } from "react";
import { usePanelDialog, usePanelNarrow } from "../usePanelDialog";
// 阶段 17m — the right-top HUD: four groups of STANDING FACTS, one fact per line, no folding.
//
// Owner direction (2026-09-21): "概览性的信息不应该放在折叠的窗口里." The panel's stack used to
// hold 概览 as a collapsible section, so the state of the work was one click away from being
// read. This card is the answer Codex ships: a floating panel, anchored top-right, that states
// what is running, where it is running, what waits on the person, and what is connected.
//
// Three rules this file obeys, all of them from the design spec §4/§6:
//   · every line is a FACT with its value right-aligned — no controls inside the card;
//   · groups are NOT collapsible (folding is for long content, not for hierarchy);
//   · every number comes from `useHudFacts()` — the same provider the panel's docked header
//     reads, so the two can never disagree.
//
// The only interactive things here are "doors": a right-side affordance that goes to the place
// that OWNS the fact (the inbox, the panel's own tab, the integrations surface). A door never
// edits, approves or dismisses anything.

import { useTranslation } from "react-i18next";
import { useHudFacts, type HudFactRow } from "../hudFacts";
// B2 (R15): the derivation itself lives in `../hudRows`, because the top strip's standing head
// renders three of these same rows. One derivation, two renderers — a second one here is exactly
// the drift this file's header warns about.
import { buildHudRows, formatNextRun } from "../hudRows";
import { Icon } from "./Icon";

export { formatNextRun };

/** A command line is the fact; a 200-character one is not. Truncate for display only. */
const shorten = (text: string, max = 44) =>
  text.length > max ? `${text.slice(0, max - 1)}…` : text;

function Row({ row }: { row: HudFactRow }) {
  return (
    <div className="hud-row" data-testid={`hud-row-${row.id}`}>
      <span
        className="hud-row-label"
        data-testid={`hud-label-${row.id}`}
        title={row.detail || row.label}
      >
        {row.label}
        {row.detail ? <span className="hud-row-detail">{row.detail}</span> : null}
      </span>
      <span
        className={
          "hud-row-value" +
          (row.tone === "warn" ? " hud-row-value-warn" : "") +
          (row.tone === "quiet" ? " hud-row-value-quiet" : "")
        }
        data-testid={`hud-fact-${row.id}`}
      >
        {row.value}
      </span>
    </div>
  );
}

function Group({
  id,
  title,
  rows,
  children,
  door,
}: {
  id: string;
  title: string;
  rows: HudFactRow[];
  children?: React.ReactNode;
  door?: React.ReactNode;
}) {
  return (
    <section className="hud-group" data-testid={`hud-group-${id}`}>
      <div className="hud-group-head">
        <span className="hud-group-title">{title}</span>
        {door}
      </div>
      {rows.map((row) => (
        <Row key={row.id} row={row} />
      ))}
      {children}
    </section>
  );
}

export function HudPanel({
  onClose,
  visible = true,
  onOpenPanel,
  onOpenInbox,
  onOpenIntegrations,
}: {
  onClose: () => void;
  visible?: boolean;
  /** "去那个地方" for 子智能体 / 后台进程 / 产物 — the panel view that owns the list. */
  onOpenPanel: (tab: "review" | "artifacts") => void;
  onOpenInbox: () => void;
  onOpenIntegrations: () => void;
}) {
  const { t } = useTranslation();
  const panelRef = useRef<HTMLElement>(null);
  const narrow = usePanelNarrow(panelRef, ".main-chat", 800, visible);
  usePanelDialog(panelRef, narrow && visible, "conversation-overview", onClose);
  useEffect(() => {
    if (!visible || narrow) return;
    const available = (element: HTMLElement) => {
      if (!element.isConnected || !element.getClientRects().length) return false;
      for (let node: HTMLElement | null = element; node; node = node.parentElement) {
        const style = getComputedStyle(node);
        if (node.hidden || node.inert || node.getAttribute("aria-hidden") === "true"
            || style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") return false;
      }
      return true;
    };
    // Capture child ownership before a menu/dialog removes itself in its own
    // Escape handler. One key must not close both that layer and the overview.
    let childEscape: KeyboardEvent | null = null;
    const childOpen = () => [...document.querySelectorAll<HTMLElement>('[role="menu"], [role="listbox"], [role="dialog"], [aria-modal="true"], dialog[open], .dd-menu, [data-testid="mode-menu"], [data-testid="space-popover"], [data-testid="usage-popover"], [data-testid="skill-popup"]')].some(available);
    const rememberChild = (event: KeyboardEvent) => { if (event.key === "Escape") childEscape = childOpen() ? event : null; };
    const escape = (event: KeyboardEvent) => {
      const panel = panelRef.current;
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event === childEscape
          || !panel || !available(panel) || childOpen()) return;
      const conversation = panel.closest(".main-chat");
      const unfocused = (target: EventTarget | null) => target === document || target === document.body || target === document.documentElement;
      const target = unfocused(event.target) ? document.activeElement : event.target;
      if (!unfocused(target) && !(target instanceof Node && (conversation?.contains(target) || panel.contains(target)))) return;
      event.preventDefault(); event.stopPropagation();
      onClose();
      // The narrow dialog owns its focus restoration. A wide overview returns
      // only to the still-visible trigger in this conversation, never the rail.
      const trigger = [...(conversation?.querySelectorAll<HTMLButtonElement>('[data-testid="hud-toggle"]') || [])]
        .find(button => available(button) && !button.disabled);
      trigger?.focus({ preventScroll: true });
    };
    document.addEventListener("keydown", rememberChild, true);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("keydown", rememberChild, true); document.removeEventListener("keydown", escape); };
  }, [visible, narrow, onClose]);
  const { facts } = useHudFacts();
  const { background } = facts;
  // ONE derivation for both renderers (card + top strip's standing head): see `../hudRows`.
  const {
    running: runningRows,
    environment: envRows,
    attention: attentionRows,
    sources: sourceRows,
    unreadCount,
  } = buildHudRows(facts, t);

  return (
    <>
    {narrow && visible && <button type="button" data-panel-backdrop="conversation-overview" className="conversation-aux-backdrop" tabIndex={-1} aria-label={t("hud.close")} onClick={onClose} />}
    <section hidden={!visible} ref={panelRef} tabIndex={-1}
      className={"hud-panel" + (narrow ? " is-narrow" : "")}
      role={narrow ? "dialog" : "region"} aria-modal={(narrow && visible) || undefined}
      aria-label={t("hud.title")}
      data-testid="hud-panel"
    >
      <div className="hud-head">
        <span className="hud-title">{t("hud.title")}</span>
        <button
          className="hud-icon-btn"
          aria-label={t("hud.close")}
          title={t("hud.close")}
          data-testid="hud-close"
          onClick={onClose}
        >
          <Icon name="x" size={13} />
        </button>
      </div>

      <Group
        id="running"
        title={t("hud.groupRunning")}
        rows={runningRows}
        door={
          // A door, not an action: it opens the panel's 审查 view, which owns the records.
          <button
            className="hud-door"
            aria-label={t("hud.openRunning")}
            title={t("hud.openRunning")}
            data-testid="hud-door-running"
            onClick={() => onOpenPanel("review")}
          >
            <Icon name="chevronRight" size={12} />
          </button>
        }
      >
        {background.ok && background.value.rows.length > 0 && (
          <ul className="hud-proc-list" data-testid="hud-proc-list">
            {background.value.rows.map((task) => (
              <li className="hud-proc" key={task.task_id} data-testid={`hud-proc-${task.task_id}`}>
                <Icon name="code" size={11} className="hud-proc-icon" />
                <span className="hud-proc-cmd" title={task.command}>
                  {shorten(task.command)}
                </span>
                <span className="hud-proc-status">{t(`hud.proc.${task.status}`, task.status)}</span>
              </li>
            ))}
          </ul>
        )}
      </Group>

      <Group
        id="environment"
        title={t("hud.groupEnvironment")}
        rows={envRows}
        door={
          <button
            className="hud-door"
            aria-label={t("hud.openEnvironment")}
            title={t("hud.openEnvironment")}
            data-testid="hud-door-environment"
            onClick={() => onOpenPanel("artifacts")}
          >
            <Icon name="chevronRight" size={12} />
          </button>
        }
      />

      <Group
        id="attention"
        title={t("hud.groupAttention")}
        rows={attentionRows}
        door={
          <button
            className="hud-door"
            aria-label={t("hud.openInbox")}
            title={t("hud.openInbox")}
            data-testid="hud-door-inbox"
            onClick={onOpenInbox}
          >
            <Icon name="chevronRight" size={12} />
          </button>
        }
      />

      <Group
        id="sources"
        title={t("hud.groupSources")}
        rows={sourceRows}
        door={
          <button
            className="hud-door"
            aria-label={t("hud.openIntegrations")}
            title={t("hud.openIntegrations")}
            data-testid="hud-door-integrations"
            onClick={onOpenIntegrations}
          >
            {t("hud.seeAll")}
          </button>
        }
      />

      {/* 一个源读不到时，除了那一行自己写"读不到"，这里再给一句总数——省得用户以为整张卡都是
          新鲜读数（对抗审计 R5-a：诚实不是"少说"，而是"说清哪一块不确定"）。 */}
      {facts.loaded && unreadCount > 0 && (
        <div className="hud-foot" data-testid="hud-unreadable-count">
          {t("hud.someUnreadable", { count: unreadCount })}
        </div>
      )}
    </section></>
  );
}
