import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { createNote } from "../api/soulMemoryNotes";
import "./QuickCaptureModal.css";

export type QuickCaptureMode = "note" | "task" | "memory" | "preference";

type CanonicalCaptureTab = "note" | "task" | "memory";

export type QuickCaptureSubmitResult = void | {
  ok?: boolean;
  error?: string;
  already_present?: boolean;
};

export type QuickCaptureTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface QuickCaptureModalProps {
  open: boolean;
  onClose: () => void;
  onSubmitTask: (text: string) => QuickCaptureSubmitResult | Promise<QuickCaptureSubmitResult>;
  onSavePreference: (text: string) => QuickCaptureSubmitResult | Promise<QuickCaptureSubmitResult>;
  /** Optional fragmented note capture handler (defaults to POST /v1/notes + Soul extraction). */
  onSaveNote?: (text: string) => QuickCaptureSubmitResult | Promise<QuickCaptureSubmitResult>;
  /** Optional unified memory capture handler (falls back to onSavePreference). */
  onSaveMemory?: (text: string) => QuickCaptureSubmitResult | Promise<QuickCaptureSubmitResult>;
  /** Initial capture mode when opened (defaults to "note"). */
  initialMode?: QuickCaptureMode;
  /** Optional active workspace label shown as subtle context. */
  workspaceLabel?: string;
  /** Optional translator; falls back cleanly to zh/en copy until locale keys are wired. */
  t?: QuickCaptureTranslateFn;
}

const FOCUSABLE_SELECTOR = [
  "button:not([disabled])",
  "[href]",
  "input:not([disabled])",
  "textarea:not([disabled])",
  "select:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

const TAB_ORDER: CanonicalCaptureTab[] = ["note", "task", "memory"];

function toCanonicalTab(mode: QuickCaptureMode): CanonicalCaptureTab {
  if (mode === "task") return "task";
  if (mode === "memory" || mode === "preference") return "memory";
  return "note";
}

/**
 * Global shortcut + desktop tray/Tauri native event listener
 * (`⌘⇧Space` / `Ctrl+Shift+Space` and `coworker:quick-ask`).
 * Ignores active IME composition so CJK input is never interrupted.
 */
export function useQuickCaptureShortcut(onOpen: () => void, enabled = true) {
  useEffect(() => {
    if (!enabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      if ((event.metaKey || event.ctrlKey) && event.shiftKey && !event.altKey && event.code === "Space") {
        event.preventDefault();
        onOpen();
      }
    };
    const onCustomEvent = () => onOpen();
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("coworker:quick-ask", onCustomEvent);

    let disposed = false;
    let unlistenTauri: (() => void) | null = null;
    const tauriListen = (globalThis as Record<string, unknown>).__TAURI__ as
      | { event?: { listen?: (event: string, cb: () => void) => Promise<() => void> } }
      | undefined;
    if (tauriListen?.event?.listen) {
      void tauriListen.event
        .listen("coworker:quick-ask", () => {
          if (!disposed) onOpen();
        })
        .then((fn) => {
          if (disposed) fn();
          else unlistenTauri = fn;
        })
        .catch(() => {});
    }

    return () => {
      disposed = true;
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("coworker:quick-ask", onCustomEvent);
      if (unlistenTauri) unlistenTauri();
    };
  }, [enabled, onOpen]);
}

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

export function QuickCaptureModal({
  open,
  onClose,
  onSubmitTask,
  onSavePreference,
  onSaveNote,
  onSaveMemory,
  initialMode = "note",
  workspaceLabel,
  t: tProp,
}: QuickCaptureModalProps) {
  const { t: i18nT, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");
  const titleId = useId();
  const helperId = useId();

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

  const [mode, setMode] = useState<CanonicalCaptureTab>(() => toCanonicalTab(initialMode));
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const dialogRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // Capture prior focus on open, reset transient dialog state, auto-focus input,
  // and restore focus on close so the underlying page stays untouched.
  useEffect(() => {
    if (!open) return;
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setMode(toCanonicalTab(initialMode));
    setText("");
    setError("");
    setSubmitting(false);
    inputRef.current?.focus();

    return () => {
      const prev = previousFocusRef.current;
      previousFocusRef.current = null;
      if (prev && prev.isConnected && typeof prev.focus === "function") {
        prev.focus();
      }
    };
  }, [initialMode, open]);

  if (!open) return null;

  const focusables = (): HTMLElement[] => {
    const root = dialogRef.current;
    if (!root) return [];
    return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
      (el) => !el.hasAttribute("disabled") && el.getAttribute("aria-hidden") !== "true",
    );
  };

  const defaultNoteCapture = async (trimmed: string): Promise<QuickCaptureSubmitResult> => {
    const res = await createNote({ text: trimmed, domain_id: null, origin: "quick_capture" });
    if (res.ok) {
      window.dispatchEvent(new CustomEvent("coworker:notes-updated"));
      if ((res.soul_candidates_added || 0) > 0) {
        window.dispatchEvent(new CustomEvent("coworker:soul-candidates-updated"));
      }
      return { ok: true };
    }
    return { ok: false, error: res.error };
  };

  const runAction = async (targetMode: CanonicalCaptureTab) => {
    const trimmed = text.trim();
    if (!trimmed || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const handler =
        targetMode === "note"
          ? onSaveNote ?? defaultNoteCapture
          : targetMode === "memory"
            ? onSaveMemory ?? onSavePreference
            : onSubmitTask;
      const res = await handler(trimmed);
      if (!aliveRef.current) return;
      if (res && typeof res === "object" && res.ok === false) {
        setError(
          res.error ||
            copy(
              "quickCapture.submitFailed",
              "提交失败，请重试。",
              "Could not complete request. Please try again.",
            ),
        );
        return;
      }
      onClose();
    } catch (err) {
      if (!aliveRef.current) return;
      const msg = err instanceof Error && err.message ? err.message : "";
      setError(
        msg ||
          copy(
            "quickCapture.submitFailed",
            "提交失败，请重试。",
            "Could not complete request. Please try again.",
          ),
      );
    } finally {
      if (aliveRef.current) setSubmitting(false);
    }
  };

  const selectMode = (next: CanonicalCaptureTab) => {
    setMode(next);
    setError("");
    inputRef.current?.focus();
  };

  const handleDialogKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;

    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (!submitting) onClose();
      return;
    }

    if (event.key === "Tab") {
      const nodes = focusables();
      if (nodes.length === 0) {
        event.preventDefault();
        return;
      }
      const first = nodes[0];
      const last = nodes[nodes.length - 1];
      const active = document.activeElement as HTMLElement | null;
      if (event.shiftKey) {
        if (!active || active === first || !dialogRef.current?.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else if (!active || active === last || !dialogRef.current?.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    }
  };

  const handleTextareaKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key !== "Enter") return;

    // ⌘+Enter / Ctrl+Enter always saves immediately to long-term memory.
    if (event.metaKey || event.ctrlKey) {
      event.preventDefault();
      void runAction("memory");
      return;
    }
    // Shift+Enter inserts a newline.
    if (event.shiftKey) return;

    // Plain Enter executes the active mode (defaults to "note").
    event.preventDefault();
    void runAction(mode);
  };

  const handleTabKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      const idx = TAB_ORDER.indexOf(mode);
      const delta = event.key === "ArrowRight" ? 1 : -1;
      const next = TAB_ORDER[(idx + delta + TAB_ORDER.length) % TAB_ORDER.length];
      selectMode(next);
    }
  };

  const titleText = copy("quickCapture.title", "快速提问与捕获", "Quick ask & capture");
  const noteTabLabel = copy("quickCapture.modeNote", "碎片记录", "Fragmented note");
  const taskTabLabel = copy("quickCapture.modeTask", "交给助手执行", "Run with assistant");
  const memoryTabLabel = copy("quickCapture.modeMemory", "记为长期记忆", "Save to memory");

  const placeholderText =
    mode === "note"
      ? copy(
          "quickCapture.notePlaceholder",
          "随手记下一闪而过的判断、原则或工作观察…",
          "Capture a quick judgment, principle, or working observation…",
        )
      : mode === "task"
        ? copy(
            "quickCapture.taskPlaceholder",
            "输入要交给助手处理的任务或问题…",
            "Ask the assistant or describe a task to run…",
          )
        : copy(
            "quickCapture.memoryPlaceholder",
            "输入希望助手长期记住的习惯、偏好或背景信息…",
            "Write a preference, project detail, or fact to remember…",
          );

  const helperText =
    mode === "note"
      ? copy(
          "quickCapture.noteHelper",
          "按 Enter 立即存入碎片记录（默认待归类，并自动倾听潜在 Soul 洞察）；按 ⌘+Enter 可记为记忆。",
          "Press Enter to capture into Fragmented Notes (unfiled by default, with background Soul discovery), or ⌘+Enter to save to memory.",
        )
      : mode === "task"
        ? copy(
            "quickCapture.taskHelper",
            "按 Enter 立即交给助手执行；按 ⌘+Enter 可直接存为长期记忆。",
            "Press Enter to send to the assistant, or ⌘+Enter to save to memory.",
          )
        : copy(
            "quickCapture.memoryHelper",
            "按 Enter 立即记入长期记忆（身份、偏好、项目或事实），不打断当前工作。",
            "Press Enter to store this in long-term memory without leaving your current page.",
          );

  const submitLabel =
    mode === "note"
      ? copy("quickCapture.submitNote", "存入碎片记录", "Save note")
      : mode === "task"
        ? copy("quickCapture.submitTask", "交给助手执行", "Send to assistant")
        : copy("quickCapture.submitMemory", "存入记忆", "Save memory");

  return (
    <div className="qcap-root" data-testid="quick-capture-root">
      <div
        className="qcap-scrim"
        data-testid="quick-capture-scrim"
        onClick={() => {
          if (!submitting) onClose();
        }}
      />
      <div
        ref={dialogRef}
        className="qcap-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={helperId}
        data-testid="quick-capture-modal"
        onKeyDown={handleDialogKeyDown}
      >
        <div className="qcap-header">
          <div className="qcap-title-group">
            <Icon name="sparkle" size={16} className="qcap-title-icon" />
            <h2 id={titleId} className="qcap-title">
              {titleText}
            </h2>
            {workspaceLabel && (
              <span
                className="qcap-workspace-badge"
                title={workspaceLabel}
                data-testid="quick-capture-workspace"
              >
                {workspaceLabel}
              </span>
            )}
          </div>
          <button
            type="button"
            className="qcap-close"
            onClick={() => {
              if (!submitting) onClose();
            }}
            aria-label={copy("quickCapture.close", "关闭", "Close")}
            title={copy("quickCapture.close", "关闭", "Close")}
            data-testid="quick-capture-close"
          >
            <Icon name="x" size={15} />
          </button>
        </div>

        <div className="qcap-tabs-wrap">
          <div
            className="qcap-tabs"
            role="tablist"
            aria-label={copy("quickCapture.modeSwitchAria", "选择处理方式", "Choose capture mode")}
          >
            <button
              type="button"
              role="tab"
              aria-selected={mode === "note"}
              className={`qcap-tab${mode === "note" ? " is-active" : ""}`}
              data-testid="quick-capture-mode-note"
              onClick={() => selectMode("note")}
              onKeyDown={handleTabKeyDown}
            >
              <span>{noteTabLabel}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === "task"}
              className={`qcap-tab${mode === "task" ? " is-active" : ""}`}
              data-testid="quick-capture-mode-task"
              onClick={() => selectMode("task")}
              onKeyDown={handleTabKeyDown}
            >
              <span>{taskTabLabel}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === "memory"}
              className={`qcap-tab${mode === "memory" ? " is-active" : ""}`}
              data-testid="quick-capture-mode-memory"
              onClick={() => selectMode("memory")}
              onKeyDown={handleTabKeyDown}
            >
              <span>{memoryTabLabel}</span>
            </button>
          </div>
        </div>

        <div className="qcap-body">
          <textarea
            ref={inputRef}
            className="qcap-textarea"
            rows={3}
            value={text}
            disabled={submitting}
            placeholder={placeholderText}
            aria-label={placeholderText}
            data-testid="quick-capture-input"
            onChange={(e) => {
              setText(e.target.value);
              if (error) setError("");
            }}
            onKeyDown={handleTextareaKeyDown}
          />
          <p id={helperId} className="qcap-helper">
            {helperText}
          </p>
          {error && (
            <div className="qcap-error" role="alert" data-testid="quick-capture-error">
              {error}
            </div>
          )}
        </div>

        <div className="qcap-footer">
          <span className="qcap-hints">
            <span className="qcap-hint">
              <kbd className="qcap-kbd">↵</kbd>
              <span>
                {mode === "note"
                  ? copy("quickCapture.hintNote", "记录灵感", "Save note")
                  : mode === "task"
                    ? copy("quickCapture.hintTask", "执行", "Run")
                    : copy("quickCapture.hintMemory", "存入记忆", "Save memory")}
              </span>
            </span>
            <span className="qcap-hint">
              <kbd className="qcap-kbd">⌘↵</kbd>
              <span>{copy("quickCapture.hintMemory", "存入记忆", "Save memory")}</span>
            </span>
            <span className="qcap-hint">
              <kbd className="qcap-kbd">Esc</kbd>
              <span>{copy("quickCapture.hintClose", "关闭", "Close")}</span>
            </span>
          </span>

          <div className="qcap-actions">
            <button
              type="button"
              className="qcap-btn"
              disabled={submitting}
              onClick={onClose}
              data-testid="quick-capture-cancel"
            >
              {copy("quickCapture.cancel", "取消", "Cancel")}
            </button>
            <button
              type="button"
              className="qcap-btn qcap-btn-primary"
              disabled={submitting || text.trim() === ""}
              onClick={() => void runAction(mode)}
              data-testid="quick-capture-submit"
            >
              {submitting
                ? copy("quickCapture.submitting", "正在处理…", "Working…")
                : submitLabel}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
