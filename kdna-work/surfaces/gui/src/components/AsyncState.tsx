import { useTranslation } from "react-i18next";
import type { ReactNode } from "react";

// The state three-piece set (loading / empty / error) as ONE data-driven note —
// the abstraction layer above PageShell. Every async section on every surface
// renders its non-ready states through here so the three states look and read
// the same app-wide (pre-AsyncState each view hand-wrote its own, and several
// faked errors into empty states — a honesty defect, not just a visual one).
//
// `ready` passes children through untouched; the component never owns layout.

export type AsyncState = "loading" | "empty" | "error" | "ready";

export function AsyncNote({
  kind,
  text,
  onRetry,
  testId,
}: {
  kind: "loading" | "empty" | "error";
  text?: string;
  onRetry?: () => void;
  testId?: string;
}) {
  const { t } = useTranslation();
  const label =
    text ??
    (kind === "loading"
      ? t("state.loading")
      : kind === "empty"
        ? t("state.empty")
        : t("state.error"));
  return (
    <div
      className={`flex items-center gap-t2 text-caption ${
        kind === "error" ? "text-danger" : "text-faint"
      }`}
      data-testid={testId}
      role={kind === "error" ? "alert" : undefined}
    >
      {kind === "loading" ? (
        <span className="w-t1 h-t1 rounded-pill bg-faint animate-pulse" aria-hidden />
      ) : (
        <span aria-hidden>{kind === "error" ? "⚠" : "·"}</span>
      )}
      <span>{label}</span>
      {kind === "error" && onRetry && (
        <button
          className="text-caption text-accent shrink-0"
          onClick={onRetry}
          data-testid={testId ? `${testId}-retry` : undefined}
        >
          {t("state.retry")}
        </button>
      )}
    </div>
  );
}

export function AsyncBlock({
  state,
  loadingText,
  emptyText,
  errorText,
  onRetry,
  testId,
  children,
}: {
  state: AsyncState;
  loadingText?: string;
  emptyText?: string;
  errorText?: string;
  onRetry?: () => void;
  /** stamped onto the note as `${testId}-${state}` for loading/empty/error */
  testId?: string;
  children: ReactNode;
}) {
  if (state === "ready") return <>{children}</>;
  return (
    <AsyncNote
      kind={state}
      text={state === "loading" ? loadingText : state === "empty" ? emptyText : errorText}
      onRetry={onRetry}
      testId={testId ? `${testId}-${state}` : undefined}
    />
  );
}
