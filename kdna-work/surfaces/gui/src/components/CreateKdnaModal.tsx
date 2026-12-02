import { useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { usePanelDialog } from "../usePanelDialog";

// Creation doorway (owner decision 2026-08-07, narrative baseline §3.1):
// creating a KDNA is A TASK, not a form. This modal collects the minimum —
// one intent line + an optional material source — then hands off to a fresh
// session where the agent interviews/refines (kdna_create / kdna_studio_create
// tools). The legacy manual form stays behind "manual" for power users.
export type CreateSource = "none" | "obsidian" | "feishu";

export function CreateKdnaModal({
  onClose,
  onStartConversation,
  onManual,
}: {
  onClose: () => void;
  onStartConversation: (intent: string, source: CreateSource) => void;
  onManual: () => void;
}) {
  const { t } = useTranslation();
  const [intent, setIntent] = useState("");
  const [source, setSource] = useState<CreateSource>("none");
  const dialog = useRef<HTMLDivElement>(null);
  const dialogId = useId();
  usePanelDialog(dialog, true, dialogId, onClose);

  return createPortal(
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-black/50 p-4"
      onClick={onClose}
      data-testid="create-kdna-modal"
    >
      <div
        ref={dialog} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby={`${dialogId}-title`}
        className="w-[520px] max-w-full max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-tokxl border border-line bg-panel p-t6 shadow-e3"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-t3">
          <h2 id={`${dialogId}-title`} className="text-title font-semibold tracking-tight">{t("createModal.title")}</h2>
          <button type="button" className="shrink-0 text-muted" aria-label={t("common.close")} onClick={onClose}>×</button>
        </div>
        <p className="text-caption text-muted mt-t1 leading-relaxed">{t("createModal.hint")}</p>

        <label htmlFor={`${dialogId}-intent`} className="text-caption font-semibold text-muted block mt-t4 mb-t1">
          {t("createModal.intentLabel")}
        </label>
        <textarea
          id={`${dialogId}-intent`}
          className="w-full h-20 rounded-tokmd border border-line bg-paper px-t3 py-t2 text-body text-ink outline-none focus:border-accent resize-none"
          placeholder={t("createModal.intentPh")}
          value={intent}
          onChange={(e) => setIntent(e.target.value)}
          data-testid="create-kdna-intent"
        />

        <div className="text-caption font-semibold text-muted mt-t3 mb-t1">
          {t("createModal.sourceLabel")}
        </div>
        <div className="flex gap-t2 flex-wrap">
          {(["none", "obsidian", "feishu"] as const).map((s) => (
            <button
              key={s}
              aria-pressed={source === s}
              className={`px-t3 py-t1 rounded-pill text-caption border transition-colors duration-fast ease-tok ${
                source === s ? "bg-accentSoft text-accent border-lineStrong" : "border-line text-muted"
              }`}
              onClick={() => setSource(s)}
              data-testid={`create-kdna-source-${s}`}
            >
              {s === "none" ? t("createModal.sourceNone") : s === "obsidian" ? "Obsidian" : t("createModal.sourceFeishu")}
            </button>
          ))}
        </div>

        <div className="flex items-center justify-between gap-t3 mt-t6">
          <button
            className="text-caption text-faint hover:text-muted"
            onClick={onManual}
            data-testid="create-kdna-manual"
          >
            {t("createModal.manual")}
          </button>
          <button
            className="px-t4 py-t2 rounded-tokmd bg-accent text-white text-body font-medium hover:opacity-95 shrink-0"
            onClick={() => onStartConversation(intent.trim(), source)}
            data-testid="create-kdna-start"
          >
            {t("createModal.start")}
          </button>
        </div>
      </div>
    </div>, document.body
  );
}
