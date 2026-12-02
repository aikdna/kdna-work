import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  closeBrowser,
  getBrowserState,
  handBackBrowser,
  navigateBrowser,
  pauseBrowser,
  resumeBrowser,
  takeBrowserScreenshot,
  takeOverBrowser,
  type BrowserActionResult,
  type BrowserEventSummary,
  type BrowserState,
  type SharedBrowserSessionState,
} from "../api";
import { normalizeExternalUrl, openExternal, systemOpenChannel } from "../tauri";

export type { BrowserActionResult, BrowserEventSummary, SharedBrowserSessionState };
export type SharedBrowserState = BrowserState;

export interface BrowserPaneProps {
  visible: boolean;
  /** Optional API overrides for tests or custom wiring; defaults to live /v1/browser/* routes. */
  getState?: () => Promise<SharedBrowserState>;
  onTakeScreenshot?: () => Promise<SharedBrowserState & { ok?: boolean; error?: string }>;
  onClose?: () => Promise<{ ok?: boolean; error?: string }>;
  onTakeOver?: () => Promise<BrowserActionResult | SharedBrowserState | void>;
  onHandBack?: () => Promise<BrowserActionResult | SharedBrowserState | void>;
  onPause?: () => Promise<BrowserActionResult | SharedBrowserState | void>;
  onResume?: () => Promise<BrowserActionResult | SharedBrowserState | void>;
  onNavigate?: (url: string) => Promise<BrowserActionResult | SharedBrowserState | void>;
}

const POLL_IDLE_MS = 4000;
const POLL_AGENT_DRIVING_MS = 1200;

const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error));

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

function isFullBrowserState(value: unknown): value is SharedBrowserState {
  if (!value || typeof value !== "object") return false;
  return "open" in value && "url" in value;
}

type VoidedApprovalCarrier = {
  voided_approval_count?: number;
  voided_approvals?: string[] | number;
} | null | undefined;

function readVoidedApprovalCount(data: VoidedApprovalCarrier): number | undefined {
  if (typeof data?.voided_approval_count === "number") return data.voided_approval_count;
  if (Array.isArray(data?.voided_approvals)) return data.voided_approvals.length;
  if (typeof data?.voided_approvals === "number") return data.voided_approvals;
  return undefined;
}

export function getVoidedApprovalCount(data: VoidedApprovalCarrier): number {
  return typeof data?.voided_approval_count === "number"
    ? data.voided_approval_count
    : Array.isArray(data?.voided_approvals)
      ? data.voided_approvals.length
      : typeof data?.voided_approvals === "number"
        ? data.voided_approvals
        : 0;
}

function formatEventTime(at?: number): string {
  if (typeof at !== "number" || !Number.isFinite(at)) return "";
  const ms = at > 1e12 ? at : at * 1000;
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return "";
  return d.toTimeString().slice(0, 8);
}

export function BrowserPane({
  visible,
  getState,
  onTakeScreenshot,
  onClose,
  onTakeOver,
  onHandBack,
  onPause,
  onResume,
  onNavigate,
}: BrowserPaneProps) {
  const { t, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");

  const copy = useCallback(
    (key: string, zhText: string, enText: string, vars?: Record<string, string | number>): string => {
      if (i18n?.isInitialized && i18n.exists(key)) {
        return String(t(key, vars));
      }
      return interpolate(isEn ? enText : zhText, vars);
    },
    [i18n, isEn, t],
  );

  const [load, setLoad] = useState<
    { state: "loading" } | { state: "error"; message: string } | { state: "ready"; data: SharedBrowserState }
  >({ state: "loading" });
  const [busy, setBusy] = useState("");
  const [actionError, setActionError] = useState("");
  const [takeoverNotice, setTakeoverNotice] = useState("");
  const [handoffNote, setHandoffNote] = useState("");
  const [address, setAddress] = useState("");
  const [addressNote, setAddressNote] = useState("");
  const [addressError, setAddressError] = useState("");
  const [addressCopying, setAddressCopying] = useState(false);

  const addressAction = useRef(0);
  const copyingAddress = useRef(false);
  const alive = useRef(true);

  // Keep latest handlers in refs so unstable inline props never reset polling timers.
  const handlersRef = useRef({
    getState,
    onTakeScreenshot,
    onClose,
    onTakeOver,
    onHandBack,
    onPause,
    onResume,
    onNavigate,
  });
  handlersRef.current = {
    getState,
    onTakeScreenshot,
    onClose,
    onTakeOver,
    onHandBack,
    onPause,
    onResume,
    onNavigate,
  };

  useLayoutEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const show = useCallback((data: SharedBrowserState) => {
    if (alive.current) setLoad({ state: "ready", data });
  }, []);

  const refresh = useCallback(() => {
    const fetchState = handlersRef.current.getState ?? (() => getBrowserState() as Promise<SharedBrowserState>);
    fetchState()
      .then(show)
      .catch((error) => {
        if (alive.current) setLoad({ state: "error", message: errorText(error) });
      });
  }, [show]);

  const data = load.state === "ready" ? load.data : null;
  const sessionState: SharedBrowserSessionState | undefined = data?.session_state;
  const open = Boolean(data?.open) && sessionState !== "closed";
  const isAgentDriving = open && sessionState === "agent-driving";
  const isHumanDriving = open && sessionState === "human-driving";
  const isPaused = open && sessionState === "paused";
  const hasSharedSession = Boolean(
    sessionState ||
      data?.surface_id ||
      typeof data?.pending_approval_count === "number" ||
      readVoidedApprovalCount(data) !== undefined ||
      (Array.isArray(data?.recent_events) && data.recent_events.length > 0),
  );

  // Immediate refresh whenever the pane becomes visible.
  useEffect(() => {
    if (!visible) return;
    refresh();
  }, [refresh, visible]);

  // Adaptive polling: 1.2s while agent is actively driving, 4s otherwise; paused when hidden.
  const pollDelay = isAgentDriving ? POLL_AGENT_DRIVING_MS : POLL_IDLE_MS;
  useEffect(() => {
    if (!visible) return;
    const id = window.setInterval(refresh, pollDelay);
    return () => window.clearInterval(id);
  }, [pollDelay, refresh, visible]);

  const channel = systemOpenChannel();
  const addressHeading = isHumanDriving
    ? copy("rail.browserNavigateHeading", "导航共享页面", "Navigate shared page")
    : t(channel === "none" ? "rail.browserCopyHeading" : "rail.browserOpenHeading");

  const applyActionResult = (
    res: BrowserActionResult | SharedBrowserState | void,
    fallbackPatch?: Partial<SharedBrowserState>,
  ): { failed: boolean; error?: string; voided?: number } => {
    if (res && typeof res === "object" && "ok" in res && res.ok === false) {
      return { failed: true, error: res.error };
    }
    if (isFullBrowserState(res)) {
      show(res);
      return { failed: false, voided: readVoidedApprovalCount(res) };
    }
    if (res && typeof res === "object" && res.state && isFullBrowserState(res.state)) {
      show(res.state);
      return {
        failed: false,
        voided: readVoidedApprovalCount(res) ?? readVoidedApprovalCount(res.state),
      };
    }
    if (data) {
      const nextSessionState =
        res && typeof res === "object" && "session_state" in res && res.session_state
          ? res.session_state
          : fallbackPatch?.session_state;
      const nextVoidedCount =
        readVoidedApprovalCount(res && typeof res === "object" ? res : undefined) ??
        readVoidedApprovalCount(fallbackPatch);
      const nextVoidedRaw =
        res && typeof res === "object" && res.voided_approvals !== undefined
          ? res.voided_approvals
          : fallbackPatch?.voided_approvals;
      const nextUrl =
        res && typeof res === "object" && typeof res.url === "string" && res.url
          ? res.url
          : fallbackPatch?.url;
      if (nextSessionState || typeof nextVoidedCount === "number" || nextUrl) {
        show({
          ...data,
          ...(nextSessionState ? { session_state: nextSessionState } : {}),
          ...(nextVoidedRaw !== undefined ? { voided_approvals: nextVoidedRaw } : {}),
          ...(typeof nextVoidedCount === "number" ? { voided_approval_count: nextVoidedCount } : {}),
          ...(nextUrl ? { url: nextUrl } : {}),
          ...(nextSessionState === "human-driving" ? { pending_approval_count: 0 } : {}),
        });
        return { failed: false, voided: nextVoidedCount };
      }
    }
    refresh();
    return {
      failed: false,
      voided: readVoidedApprovalCount(res && typeof res === "object" ? res : undefined),
    };
  };

  const shutter = async () => {
    setBusy("shot");
    setActionError("");
    try {
      const fn = handlersRef.current.onTakeScreenshot ?? takeBrowserScreenshot;
      show((await fn()) as SharedBrowserState);
    } catch (error) {
      if (alive.current) setLoad({ state: "error", message: errorText(error) });
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const closeSession = async () => {
    setBusy("close");
    setActionError("");
    try {
      const fn = handlersRef.current.onClose ?? closeBrowser;
      const res = await fn();
      if (res?.ok === false) {
        if (alive.current) setLoad({ state: "error", message: res.error || t("rail.browserCloseFailed") });
      } else {
        if (alive.current) {
          setTakeoverNotice("");
          setHandoffNote("");
        }
        refresh();
      }
    } catch (error) {
      if (alive.current) setLoad({ state: "error", message: errorText(error) });
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const handleTakeOver = async () => {
    setBusy("takeover");
    setActionError("");
    setHandoffNote("");
    try {
      const fn = handlersRef.current.onTakeOver ?? takeOverBrowser;
      const res = await fn();
      if (!alive.current) return;
      const outcome = applyActionResult(res);
      if (outcome.failed) {
        setActionError(
          outcome.error ||
            copy("rail.browserTakeOverFailed", "未能接管浏览器，请重试。", "Could not take over browser."),
        );
      } else {
        const voided = outcome.voided ?? data?.pending_approval_count ?? 0;
        setTakeoverNotice(
          voided > 0
            ? copy(
                "rail.browserTakeOverVoidedCount",
                "已接管浏览器 · 助手已停手，待批动作已作废（共 {{count}} 项）",
                "Taken over · Assistant stopped and {{count}} pending approval(s) voided",
                { count: voided },
              )
            : copy(
                "rail.browserTakeOverNotice",
                "已接管浏览器 · 助手已停手，待批动作已作废",
                "Taken over · Assistant stopped and pending approvals voided",
              ),
        );
      }
    } catch (error) {
      if (alive.current) setActionError(errorText(error));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const handleHandBack = async () => {
    setBusy("handback");
    setActionError("");
    try {
      const fn = handlersRef.current.onHandBack ?? handBackBrowser;
      const res = await fn();
      if (!alive.current) return;
      const outcome = applyActionResult(res);
      if (outcome.failed) {
        setActionError(
          outcome.error ||
            copy("rail.browserHandBackFailed", "未能交回助手，请重试。", "Could not hand back to assistant."),
        );
      } else {
        setTakeoverNotice("");
        setHandoffNote(
          copy("rail.browserHandedBack", "已交回助手继续操作。", "Handed back to assistant."),
        );
      }
    } catch (error) {
      if (alive.current) setActionError(errorText(error));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const handlePause = async () => {
    setBusy("pause");
    setActionError("");
    try {
      const fn = handlersRef.current.onPause ?? pauseBrowser;
      const res = await fn();
      if (!alive.current) return;
      const outcome = applyActionResult(res);
      if (outcome.failed) {
        setActionError(
          outcome.error || copy("rail.browserPauseFailed", "未能暂停浏览器。", "Could not pause browser."),
        );
      }
    } catch (error) {
      if (alive.current) setActionError(errorText(error));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const handleResume = async () => {
    setBusy("resume");
    setActionError("");
    try {
      const fn = handlersRef.current.onResume ?? resumeBrowser;
      const res = await fn();
      if (!alive.current) return;
      const outcome = applyActionResult(res);
      if (outcome.failed) {
        setActionError(
          outcome.error || copy("rail.browserResumeFailed", "未能继续浏览器会话。", "Could not resume browser."),
        );
      } else {
        setTakeoverNotice("");
      }
    } catch (error) {
      if (alive.current) setActionError(errorText(error));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const submitExternalAddress = async (raw: string) => {
    if (copyingAddress.current) return;
    const action = ++addressAction.current;
    setAddressNote("");
    const url = normalizeExternalUrl(raw);
    if (!url) {
      setAddressError(t("rail.browserBadUrl"));
      return;
    }
    setAddressError("");
    if (channel === "none") {
      if (!navigator.clipboard?.writeText) {
        setAddressError(t("rail.browserCopyFailed"));
        return;
      }
      copyingAddress.current = true;
      setAddressCopying(true);
      try {
        await navigator.clipboard.writeText(url);
        if (alive.current && action === addressAction.current) setAddressNote(t("rail.browserCopied"));
      } catch {
        if (alive.current && action === addressAction.current) setAddressError(t("rail.browserCopyFailed"));
      } finally {
        copyingAddress.current = false;
        if (alive.current) setAddressCopying(false);
      }
      return;
    }
    openExternal(url);
    setAddressNote(t("rail.openRequested"));
  };

  const submitSharedNavigate = async (raw: string) => {
    const action = ++addressAction.current;
    setAddressNote("");
    const url = normalizeExternalUrl(raw);
    if (!url) {
      setAddressError(t("rail.browserBadUrl"));
      return;
    }
    setAddressError("");
    setBusy("navigate");
    try {
      const fn = handlersRef.current.onNavigate ?? navigateBrowser;
      const res = await fn(url);
      if (!alive.current || action !== addressAction.current) return;
      const outcome = applyActionResult(res, { url });
      if (outcome.failed) {
        setAddressError(
          outcome.error ||
            copy("rail.browserNavigateFailed", "共享页面导航失败。", "Could not navigate shared page."),
        );
      } else {
        setAddressNote(
          copy("rail.browserNavigated", "已在该共享页打开目标地址。", "Navigated the shared browser page."),
        );
      }
    } catch (error) {
      if (alive.current && action === addressAction.current) setAddressError(errorText(error));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const submitAddress = (raw: string) => {
    if (isHumanDriving) {
      return submitSharedNavigate(raw);
    }
    return submitExternalAddress(raw);
  };

  // Status badge preserves "浏览中" whenever open (required by visual & journey CI checks)
  // while adding clear SharedBrowserSession state indicators.
  const statusText = (() => {
    if (!open) return t("rail.browserClosed");
    if (sessionState === "agent-driving") {
      return `${t("rail.browserOpen")} · ${copy("rail.browserAgentDriving", "助手操控中", "Agent driving")}`;
    }
    if (sessionState === "human-driving") {
      return `${t("rail.browserOpen")} · ${copy("rail.browserHumanDriving", "你正在接管", "You are driving")}`;
    }
    if (sessionState === "paused") {
      return `${t("rail.browserOpen")} · ${copy("rail.browserPaused", "已暂停", "Paused")}`;
    }
    return t("rail.browserOpen");
  })();

  const statusToneClass = (() => {
    if (!open) return "border-line text-muted";
    if (isAgentDriving) return "border-okLine bg-okSoft text-ok";
    if (isHumanDriving) return "border-accent bg-accentSoft text-accent";
    if (isPaused) return "border-lineStrong bg-warnSoft text-warnInk";
    return "border-line text-muted";
  })();

  const showTakeOver = open && (isAgentDriving || isPaused || (!sessionState && Boolean(onTakeOver)));
  const showHandBack = isHumanDriving;
  const showPause = open && (isAgentDriving || isHumanDriving);
  const showResume = isPaused;
  const pendingCount = typeof data?.pending_approval_count === "number" ? data.pending_approval_count : 0;
  const voidedCount = getVoidedApprovalCount(data);
  const recentEvents = Array.isArray(data?.recent_events) ? data.recent_events.slice(-5).reverse() : [];

  return (
    <div data-testid="browser-view">
      <div className="rail-muted mb-t3">{t("rail.browserWhat")}</div>

      {load.state === "loading" && (
        <div className="rail-muted" data-testid="browser-loading">
          {t("common.loading")}
        </div>
      )}
      {load.state === "error" && (
        <div data-testid="browser-error">
          <div className="rail-error">{t("rail.browserUnreachable")}</div>
          <div className="rail-muted mt-t1">{load.message}</div>
          <button className="rail-action" onClick={refresh} data-testid="browser-retry">
            {t("rail.retry")}
          </button>
        </div>
      )}

      {data && (
        <>
          <div className="flex items-center gap-t2 mb-t2 flex-wrap">
            <span
              className={`inline-flex items-center gap-t1 text-caption px-2 py-[2px] rounded-pill border ${statusToneClass}`}
              data-testid="browser-status"
            >
              {isAgentDriving && (
                <span
                  aria-hidden="true"
                  className="inline-block w-2 h-2 rounded-pill bg-okDot motion-safe:animate-pulse"
                />
              )}
              <span>{statusText}</span>
            </span>
            {data.surface_id && (
              <span
                className="font-mono text-micro text-faint truncate max-w-[140px]"
                title={data.surface_id}
                data-testid="browser-surface-id"
              >
                {data.surface_id}
              </span>
            )}
            <button className="rail-action ml-auto" onClick={refresh} data-testid="browser-refresh">
              {t("rail.reload")}
            </button>
          </div>

          {/* Pending / voided approval chips when SharedBrowserSession reports them */}
          {hasSharedSession && (pendingCount > 0 || voidedCount > 0) && (
            <div className="flex flex-wrap gap-t2 mb-t2">
              {pendingCount > 0 && (
                <span
                  className="text-micro px-2 py-[2px] rounded-pill bg-warnSoft text-warnInk border border-line"
                  data-testid="browser-pending-approvals"
                >
                  {copy("rail.browserPendingApprovals", "待批动作 {{count}} 项", "{{count}} pending approval(s)", {
                    count: pendingCount,
                  })}
                </span>
              )}
              {voidedCount > 0 && (
                <span
                  className="text-micro px-2 py-[2px] rounded-pill bg-paper text-muted border border-line"
                  data-testid="browser-voided-approvals"
                >
                  {copy("rail.browserVoidedApprovals", "已作废待批 {{count}} 项", "{{count}} voided approval(s)", {
                    count: voidedCount,
                  })}
                </span>
              )}
            </div>
          )}

          {takeoverNotice && (
            <div
              className="mb-t2 px-t3 py-t2 rounded-tok border border-accent bg-accentSoft text-caption text-ink"
              role="status"
              data-testid="browser-takeover-notice"
            >
              {takeoverNotice}
            </div>
          )}

          {handoffNote && (
            <div
              className="mb-t2 px-t3 py-t2 rounded-tok border border-okLine bg-okSoft text-caption text-ok"
              role="status"
              data-testid="browser-handoff-note"
            >
              {handoffNote}
            </div>
          )}

          {actionError && (
            <div
              className="mb-t2 px-t3 py-t2 rounded-tok border border-danger bg-dangerSoft text-caption text-danger"
              role="alert"
              data-testid="browser-action-error"
            >
              {actionError}
            </div>
          )}

          {open ? (
            <div
              className={
                isHumanDriving
                  ? "p-t2 rounded-tok border border-accent bg-panel"
                  : undefined
              }
            >
              <div className="text-body text-ink break-words" data-testid="browser-title">
                {data.title || data.url}
              </div>
              <div className="rail-muted mt-t1 break-all" data-testid="browser-url">
                {data.url}
              </div>
              {data.screenshot_data_url ? (
                <img
                  className="browser-shot mt-t2"
                  src={data.screenshot_data_url}
                  alt={t("rail.browserShotAlt", { title: data.title || data.url })}
                  data-testid="browser-shot"
                />
              ) : (
                <div className="rail-muted mt-t2" data-testid="browser-no-shot">
                  {t("rail.browserNoShot")}
                </div>
              )}
              {(data.last_action || data.last_result) && (
                <div className="rail-muted mt-t2" data-testid="browser-last-action">
                  {t("rail.browserLastAction", {
                    action: [data.last_action || t("rail.browserNoAction"), data.last_result]
                      .filter(Boolean)
                      .join(" · "),
                  })}
                </div>
              )}

              {/* Shared-session handover & pause controls */}
              {(showTakeOver || showHandBack || showPause || showResume) && (
                <div className="mt-t3 flex flex-wrap gap-t2" data-testid="browser-session-controls">
                  {showTakeOver && (
                    <button
                      type="button"
                      className="rail-action border-accent text-accent font-medium"
                      onClick={() => void handleTakeOver()}
                      disabled={busy !== ""}
                      data-testid="browser-takeover"
                    >
                      {copy("rail.browserTakeOver", "接管浏览器", "Take over browser")}
                    </button>
                  )}
                  {showHandBack && (
                    <button
                      type="button"
                      className="rail-action border-okLine text-ok font-medium"
                      onClick={() => void handleHandBack()}
                      disabled={busy !== ""}
                      data-testid="browser-handback"
                    >
                      {copy("rail.browserHandBack", "交回助手", "Hand back to assistant")}
                    </button>
                  )}
                  {showPause && (
                    <button
                      type="button"
                      className="rail-action"
                      onClick={() => void handlePause()}
                      disabled={busy !== ""}
                      data-testid="browser-pause"
                    >
                      {copy("rail.browserPause", "暂停", "Pause")}
                    </button>
                  )}
                  {showResume && (
                    <button
                      type="button"
                      className="rail-action"
                      onClick={() => void handleResume()}
                      disabled={busy !== ""}
                      data-testid="browser-resume"
                    >
                      {copy("rail.browserResume", "继续", "Resume")}
                    </button>
                  )}
                </div>
              )}

              {/* Existing screenshot + close actions */}
              <div className="mt-t3 flex flex-wrap gap-t2">
                <button
                  className="rail-action"
                  onClick={() => void shutter()}
                  disabled={busy !== ""}
                  data-testid="browser-shot-now"
                >
                  {t("rail.browserShotNow")}
                </button>
                <button
                  className="rail-action"
                  onClick={() => void closeSession()}
                  disabled={busy !== ""}
                  data-testid="browser-close"
                >
                  {t("rail.browserClose")}
                </button>
              </div>
            </div>
          ) : (
            <div className="rail-muted" data-testid="browser-empty">
              {t("rail.browserEmpty")}
            </div>
          )}

          {data.last_error && (
            <div className="rail-error mt-t2 break-all" data-testid="browser-last-error">
              {data.last_error}
            </div>
          )}

          {/* Recent shared browser events timeline */}
          {recentEvents.length > 0 && (
            <details className="mt-t3 border-t border-line pt-t2" data-testid="browser-recent-events">
              <summary className="text-caption text-muted cursor-pointer">
                {copy("rail.browserRecentEvents", "最近操作记录 ({{count}})", "Recent activity ({{count}})", {
                  count: recentEvents.length,
                })}
              </summary>
              <ul className="mt-t2 p-0 list-none flex flex-col gap-t1">
                {recentEvents.map((ev, index) => {
                  const ts = formatEventTime(ev.at);
                  return (
                    <li
                      key={ev.id ?? `${ev.seq ?? index}-${ev.kind}`}
                      className="flex items-start justify-between gap-t2 text-caption text-muted"
                    >
                      <span className="break-words">{ev.body || ev.kind}</span>
                      {ts && <span className="text-micro text-faint shrink-0 font-mono">{ts}</span>}
                    </li>
                  );
                })}
              </ul>
            </details>
          )}
        </>
      )}

      {/* Address bar: navigates the shared page directly in human-driving mode,
          while preserving external open / clipboard copy actions and all testids. */}
      <div className="rail-browser-open mt-t4">
        <div className="text-caption font-medium text-ink">{addressHeading}</div>
        <div className="flex gap-t2 mt-t2 flex-wrap">
          <input
            className="rail-browser-input"
            type="url"
            inputMode="url"
            spellCheck={false}
            autoComplete="off"
            value={address}
            placeholder={t("rail.browserPlaceholder")}
            aria-label={addressHeading}
            data-testid="browser-address"
            onChange={(e) => {
              addressAction.current++;
              setAddress(e.target.value);
              setAddressError("");
              setAddressNote("");
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void submitAddress(address);
              }
            }}
          />
          {isHumanDriving && (
            <button
              type="button"
              className="rail-action border-accent text-accent font-medium"
              onClick={() => void submitSharedNavigate(address)}
              disabled={busy !== ""}
              data-testid="browser-navigate"
            >
              {copy("rail.browserNavigateAction", "前往此页", "Go")}
            </button>
          )}
          <button
            className="rail-action"
            onClick={() => void submitExternalAddress(address)}
            disabled={addressCopying}
            aria-busy={addressCopying || undefined}
            data-testid={channel === "none" ? "browser-copy-address" : "browser-open-external"}
          >
            {t(channel === "none" ? "rail.browserCopyAction" : "rail.browserOpenAction")}
          </button>
        </div>
        {addressError && (
          <div className="rail-error mt-t1" role="alert" data-testid="browser-address-error">
            {addressError}
          </div>
        )}
        {addressNote && (
          <div className="rail-muted mt-t1" role="status" data-testid="browser-address-note">
            {addressNote}
          </div>
        )}
        {channel === "none" && (
          <div className="rail-muted mt-t1" data-testid="browser-no-channel">
            {t("rail.browserNoChannel")}
          </div>
        )}
        {channel !== "none" && (
          <div className="rail-muted mt-t1" data-testid="browser-channel">
            {channel === "opener" ? t("rail.browserChannelApp") : t("rail.browserChannelWeb")}
          </div>
        )}
      </div>
    </div>
  );
}
