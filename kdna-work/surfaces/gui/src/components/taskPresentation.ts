import type { DispatchedTask } from "../api";

/** Shared presentation rules for dispatched tasks.
 *
 * A binding failure happens before the engine exists, so the user-facing copy
 * must say the task did not run — never that an execution used no judgments.
 * The raw provider/CLI error is technical detail, not the first-screen sentence.
 */

export const BINDING_FAILURE_KIND = "kdna_binding_unavailable";

export function isBindingFailure(task: { failure_kind?: string }): boolean {
  return task.failure_kind === BINDING_FAILURE_KIND;
}

export function isApprovalDenied(task: { state: string; failure_kind?: string }): boolean {
  return task.state === "failed" && task.failure_kind === "approval_denied";
}

export function taskFailureCode(task: { error?: string; failure_kind?: string }): string {
  const match = /^(KDNA_[A-Z0-9_]+)/.exec(task.error || "");
  return match?.[1] || task.failure_kind || "";
}

export function pendingTaskLabel(task: DispatchedTask): string | undefined {
  if (task.state !== "running" || !task.pending_prompt) return undefined;
  return task.pending_prompt.kind === "approval" ? "tasks.waitingForApproval" : "tasks.waitingForResponse";
}
