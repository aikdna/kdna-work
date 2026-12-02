import { useTranslation } from "react-i18next";
import type { AssistantModelConfiguration } from "../useAssistantModelSetup";

export function AssistantModelStatus({ configuration, onRefresh, onConfigure }: {
  configuration: AssistantModelConfiguration; onRefresh: () => void; onConfigure: () => void;
}) {
  const { t } = useTranslation();
  return <section aria-label={t("superAssistant.modelStatus")}>
    <p role={configuration.state === "error" ? "alert" : "status"} aria-live="polite">
      {t(`superAssistant.modelConfiguration.${configuration.state}`, { model: configuration.model })}
    </p>
    {configuration.state === "configured" && <p>{t("superAssistant.modelConfiguredLimit")}</p>}
    <button className="btn" onClick={onConfigure}>{t("superAssistant.configureModel")}</button>
    <button className="btn" disabled={configuration.state === "loading"} onClick={onRefresh}>{t("superAssistant.checkModel")}</button>
  </section>;
}
