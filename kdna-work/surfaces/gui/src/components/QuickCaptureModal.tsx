import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import "./QuickCaptureModal.css";

export type QuickCaptureMode = "task" | "preference";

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
  /** Initial capture mode when opened (defaults to "task"). */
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

/**
 * Global shortcut + desktop tray event listener (`⌘⇧Space` / `Ctrl+Shift+Space` and `coworker:quick-ask`).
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
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("coworker:quick-ask", onCustomEvent);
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
  initialMode = "task",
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

  const [mode, setMode] = useState<QuickCaptureMode>(initialMode);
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
    setMode(initialMode);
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

  const runAction = async (targetMode: QuickCaptureMode) => {
    const trimmed = text.trim();
    if (!trimmed || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const handler = targetMode === "preference" ? onSavePreference : onSubmitTask;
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

  const selectMode = (next: QuickCaptureMode) => {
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

    // ⌘+Enter / Ctrl+Enter always captures as a long-term preference immediately.
    if (event.metaKey || event.ctrlKey) {
      event.preventDefault();
      void runAction("preference");
      return;
    }
    // Shift+Enter inserts a newline.
    if (event.shiftKey) return;

    // Plain Enter executes the active mode (defaults to "task").
    event.preventDefault();
    void runAction(mode);
  };

  const handleTabKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      selectMode(mode === "task" ? "preference" : "task");
    }
  };

  const titleText = copy("quickCapture.title", "快速提问与捕获", "Quick ask & capture");
  const taskTabLabel = copy("quickCapture.modeTask", "交给助手执行", "Run with assistant");
  const prefTabLabel = copy("quickCapture.modePreference", "记为一条偏好", "Save as preference");
  const placeholderText =
    mode === "task"
      ? copy(
          "quickCapture.taskPlaceholder",
          "输入要交给助手处理的任务或问题…",
          "Ask the assistant or describe a task to run…",
        )
      : copy(
          "quickCapture.preferencePlaceholder",
          "输入希望助手长期记住的习惯或偏好，例如「回复先给结论」…",
          "Write a preference to remember, e.g. lead with conclusions…",
        );
  const helperText =
    mode === "task"
      ? copy(
          "quickCapture.taskHelper",
          "按 Enter 立即交给助手执行；按 ⌘+Enter 可直接存为长期偏好。",
          "Press Enter to send to the assistant, or ⌘+Enter to save as a preference.",
        )
      : copy(
          "quickCapture.preferenceHelper",
          "按 Enter 或 ⌘+Enter 立即记为长期偏好，不打断当前页面。",
          "Press Enter or ⌘+Enter to save this preference without leaving your current page.",
        );
  const submitLabel =
    mode === "task"
      ? copy("quickCapture.submitTask", "交给助手执行", "Send to assistant")
      : copy("quickCapture.submitPreference", "记为偏好", "Save preference");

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
              aria-selected={mode === "preference"}
              className={`qcap-tab${mode === "preference" ? " is-active" : ""}`}
              data-testid="quick-capture-mode-preference"
              onClick={() => selectMode("preference")}
              onKeyDown={handleTabKeyDown}
            >
              <span>{prefTabLabel}</span>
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
              <span>{copy("quickCapture.hintTask", "执行", "Run")}</span>
            </span>
            <span className="qcap-hint">
              <kbd className="qcap-kbd">⌘↵</kbd>
              <span>{copy("quickCapture.hintPreference", "记为偏好", "Save preference")}</span>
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
