import { useEffect, useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { PageBack, PageShell, PageTitle } from "./PageShell";
import { LineIllustration } from "./LineIllustration";

export function ProjectCreationWelcome({ onBack, onAssistant, onCustom }: {
  onBack: () => void;
  onAssistant: () => void;
  onCustom: () => void;
}) {
  const { t } = useTranslation();
  const headingId = useId();
  const introduction = useRef<HTMLHeadingElement>(null);

  useEffect(() => { introduction.current?.focus({ preventScroll: true }); }, []);

  return (
    <PageShell centered className="project-creation-welcome-page" width="project-creation-welcome-content" testId="project-creation-welcome">
      <PageTitle>{t("shell.newProject")}</PageTitle>
      <PageBack label={t("common.back")} testId="project-creation-back" onClick={onBack} />
      <section className="project-creation-welcome" aria-labelledby={headingId}>
        <header className="project-creation-introduction">
          <h2 id={headingId} ref={introduction} tabIndex={-1}>{t("projects.creationWelcomeTitle")}</h2>
          <p>{t("projects.creationWelcomeDescription")}<br />{t("projects.creationWelcomeContinuation")}</p>
        </header>
        <LineIllustration name="project-collaboration" className="project-creation-illustration" />
        <dl className="project-creation-benefits">
          <div><dt>{t("projects.creationContextTitle")}</dt><dd>{t("projects.creationContextDescription")}</dd></div>
          <div><dt>{t("projects.creationTeamTitle")}</dt><dd>{t("projects.creationTeamDescription")}</dd></div>
          <div><dt>{t("projects.creationProgressTitle")}</dt><dd>{t("projects.creationProgressDescription")}</dd></div>
        </dl>
        <div className="project-creation-welcome-actions">
          <button type="button" className="project-creation-assistant" data-testid="project-creation-assistant" onClick={onAssistant}>
            <span>{t("projects.creationAssistant")}</span>
            <span className="project-creation-recommended">{t("projects.creationRecommended")}</span>
          </button>
          <button type="button" className="project-creation-custom" data-testid="project-creation-custom" onClick={onCustom}>
            {t("projects.creationCustom")}
          </button>
        </div>
        <p className="project-creation-choice-help">{t("projects.creationChoiceHelp")}</p>
      </section>
    </PageShell>
  );
}
