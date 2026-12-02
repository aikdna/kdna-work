import type { InboxItem } from "./api";

/** Only the server's ownership-checked projection can move an item out of the action queue. */
export const isAssistantResult = (item: InboxItem): boolean =>
  item.assistant_task_result === true && item.session_navigation === "task" &&
  !!item.assistant_task && item.kind === "notification";

export const needsInboxAction = (item: InboxItem): boolean =>
  item.state === "pending" && !isAssistantResult(item);
