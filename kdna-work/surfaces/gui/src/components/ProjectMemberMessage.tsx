import { useTranslation } from "react-i18next";
import { memberOf, type ProjectDetailLike, type ProjectMessage } from "../projectBoard";
import { Markdown } from "./Markdown";

export function ProjectEventTime({ at }: { at?: number }) {
  if (!at || !Number.isFinite(at)) return null;
  const date = new Date(at * 1000);
  if (!Number.isFinite(date.valueOf())) return null;
  return <time className="project-event-time" dateTime={date.toISOString()} title={date.toLocaleString()}>
    {date.toLocaleString(undefined, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}
  </time>;
}

export function ProjectMemberMessage({ message, detail, memberId, assistantName, onOpenAssistant, onOpenMember }: {
  message: ProjectMessage;
  detail: ProjectDetailLike;
  memberId: string;
  assistantName?: string;
  onOpenAssistant?: () => void;
  onOpenMember?: (id: string) => void;
}) {
  const { t } = useTranslation();
  const own = message.frm === memberId;
  const system = !!message.refs?.execution;
  const otherId = own ? message.to : message.frm;
  const ownerChat = otherId === "user" && (message.kind === "ask" || message.kind === "answer");
  const other = memberOf(detail, otherId);
  const label = other?.name || (otherId === "assistant" ? assistantName || t("employeeView.superAssistant")
    : t(otherId === "owner" || otherId === "user" ? "employeeView.projectOwner" : "employeeView.unnamed"));
  const origin = t(own ? "employeeView.sentTo" : "employeeView.receivedFrom", { name: label });
  const openOther = otherId === "assistant" ? onOpenAssistant : other && other.id !== memberId && onOpenMember
    ? () => onOpenMember(other.id) : undefined;
  const preview = message.body.split("\n").find(line => line.trim())?.slice(0, 140).replace(/[*#`]/g, "");
  return <li className="project-member-event" data-direction={system ? "system" : own ? "outgoing" : "incoming"}
    data-message-id={message.id}>
    <div className="project-event-meta">
      {system ? <span>{t("employeeView.messageKind.system")}</span> : <>
        {openOther ? <button type="button" className="project-event-person" onClick={openOther}>{origin}</button> : <span>{origin}</span>}
        {otherId === "assistant" && assistantName && <span>{t("employeeView.superAssistant")}</span>}
        {message.kind !== "ask" && <span>{t(`employeeView.messageKind.${message.kind}`)}</span>}
      </>}
      <ProjectEventTime at={message.at} />
    </div>
    <div className="project-event-message">
      {message.body.length > 420 ? <details>
        <summary><span className="project-event-preview">{preview}</span>{t("employeeView.fullProjectMessage")}</summary>
        <Markdown text={message.body} formattingOnly={ownerChat} />
      </details> : <Markdown text={message.body} formattingOnly={ownerChat} />}
    </div>
  </li>;
}
