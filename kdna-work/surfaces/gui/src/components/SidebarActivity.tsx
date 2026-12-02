import { useTranslation } from "react-i18next";

/** One quiet status position: current execution takes precedence over an unread reply. */
export function SidebarActivity({running = false, unread = false, testId}: {
  running?: boolean; unread?: boolean; testId?: string;
}) {
  const {t} = useTranslation();
  if (!running && !unread) return null;
  const label = t(running ? "shell.workingNow" : "shell.unreadReply");
  return <span className="sidebar-activity" role="img" aria-label={label} title={label}
    data-testid={testId} data-state={running ? "running" : "unread"}>
    <span className={running ? "sidebar-activity-spinner" : "sidebar-activity-dot"} aria-hidden="true" />
  </span>;
}
