import { useTranslation } from "react-i18next";

export function TaskStarters({ onPrefill }: { onPrefill: (text: string) => void }) {
  const { t } = useTranslation();

  return (
    <div className="intro-chips task-starters" data-testid="intro-chips">
      <button type="button" className="intro-chip" data-testid="intro-task-folder" onClick={() => onPrefill(t("intro.folderPrompt"))}>
        {t("intro.taskFolderTitle")}
      </button>
      <button type="button" className="intro-chip" data-testid="intro-task-draft" onClick={() => onPrefill(t("intro.draftPrompt"))}>
        {t("intro.taskDraftTitle")}
      </button>
      <button type="button" className="intro-chip" data-testid="intro-task-plan" onClick={() => onPrefill(t("intro.planPrompt"))}>
        {t("intro.taskPlanTitle")}
      </button>
    </div>
  );
}
