import { useTranslation } from "react-i18next";
import { BrandMark } from "./BrandMark";
import { Icon } from "./Icon";

export function AssistantWelcome({
  name,
  modelReady,
  onConfigureModel,
}: {
  name?: string;
  modelReady: boolean;
  onConfigureModel: () => void;
  onPickPrompt?: (prompt: string) => void;
}) {
  const { t } = useTranslation();
  const displayName = (name || "").trim() || t("superAssistant.role");

  return (
    <div className="assistant-welcome" data-testid="assistant-welcome">
      <div className="assistant-welcome-mark" aria-hidden="true">
        <BrandMark size={64} mode="static" variant="ink" cropped accentCore />
      </div>
      <h2>{t("assistantDesk.welcome", { name: displayName })}</h2>
      <p className="assistant-welcome-lead">{t("assistantDesk.welcomeHelp")}</p>

      {!modelReady && (
        <button
          type="button"
          className="assistant-welcome-nudge"
          data-testid="assistant-welcome-model-nudge"
          onClick={onConfigureModel}
        >
          <span className="assistant-status-dot is-warn" aria-hidden="true" />
          <span>{t("assistantDesk.modelSetupNudge")}</span>
          <Icon name="chevronRight" size={14} />
        </button>
      )}
    </div>
  );
}
