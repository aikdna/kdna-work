import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { sendManagedProjectMemberMessage } from "../api";
import type { WorkTextDraft } from "../composerTextDraft";

type Props = {
  projectId: string;
  memberId: string;
  name: string;
  writable: boolean;
  draft: WorkTextDraft;
  onRefresh: () => Promise<void>;
  onSendStart: () => void;
};

export function ProjectMemberComposer({ projectId, memberId, name, writable, draft, onRefresh, onSendStart }: Props) {
  const { t } = useTranslation();
  const [text, setText] = useState(draft.current.text);
  const [status, setStatus] = useState<"sending" | "failed" | "noReply" | "">("");
  const sending = useRef(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const messageScope = `${projectId}#${memberId}#messages`;
  const label = t("employeeView.messageTo", { name });

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = text.trim();
    if (sending.current || !writable || !body || body.length > 4000) return;
    const request = draft.pendingId(messageScope) ?? draft.current.pendingSubmissionId ?? crypto.randomUUID();
    draft.current = { ...draft.current, pendingSubmissionId: request };
    draft.sent(messageScope, request, body);
    sending.current = true;
    setStatus("sending");
    input.current?.focus({ preventScroll: true });
    onSendStart();
    try {
      const reply = await sendManagedProjectMemberMessage(projectId, memberId, body, request);
      // A receipt for an old send can arrive after this member was reopened and edited.
      if (draft.current.text === text && draft.current.pendingSubmissionId === request) {
        draft.current = { ...draft.current, text: "", pendingSubmissionId: undefined };
      }
      setText(draft.current.text);
      setStatus(reply === "unavailable" ? "noReply" : "");
      void onRefresh();
    } catch {
      setStatus("failed");
    } finally {
      sending.current = false;
    }
  }

  return <div className="composer-wrap px-6 pt-2 pb-4">
    <form className="composer project-member-composer max-w-3xl mx-auto rounded-[18px]" onSubmit={submit}
      aria-busy={status === "sending"} data-testid="project-member-composer">
      <textarea ref={input} name="message" autoComplete="off" aria-label={label} placeholder={label}
        value={text} maxLength={4000} rows={2}
        onChange={event => {
          const next = event.currentTarget.value;
          draft.current = { ...draft.current, text: next, pendingSubmissionId: undefined };
          setText(next);
          if (!sending.current) setStatus("");
        }}
        onKeyDown={event => {
          if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          event.currentTarget.form?.requestSubmit();
        }}/>
      <div className="composer-row flex items-center justify-between gap-2 px-3 pb-2">
        <span className="text-caption text-muted" role={status === "failed" ? "alert" : "status"}>
          {!writable ? t("employeeView.conversationReadOnly")
            : status === "sending" ? t("employeeView.messageSending")
            : status === "failed" ? t("employeeView.messageFailed")
            : status === "noReply" ? t("employeeView.messageNoReply") : null}
        </span>
        <button type="submit" className="w-7 h-7 rounded-full grid place-items-center shrink-0 bg-accent text-white disabled:opacity-50"
          disabled={!writable || !text.trim() || status === "sending"} aria-label={t("composer.send")}>
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}
            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7" /></svg>
        </button>
      </div>
    </form>
  </div>;
}
