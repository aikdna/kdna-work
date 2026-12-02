import { useEffect, useId, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { PageBack, PageShell, PageTitle } from "./PageShell";
import { LineIllustration } from "./LineIllustration";

export function ProjectAssistantCreation({ children, onBack, status }: {
  children: ReactNode;
  onBack: () => void;
  status?: ReactNode;
}) {
  const { t } = useTranslation();
  const headingId = useId();
  const composer = useRef<HTMLDivElement>(null);
  useEffect(()=>{composer.current?.querySelector("textarea")?.focus();},[]);

  return (
    <PageShell className="project-assistant-creation-page" width="project-assistant-creation-content" testId="project-assistant-creation">
      <PageTitle>{t("shell.newProject")}</PageTitle>
      <PageBack label={t("common.back")} testId="project-assistant-back" onClick={onBack} />
      <section className="project-assistant-creation" aria-labelledby={headingId}>
        <LineIllustration name="project-collaboration" className="project-creation-illustration project-assistant-creation-illustration" />
        <header className="project-creation-introduction">
          <h2 id={headingId}>{t("projects.creationAssistantTitle")}</h2>
          <p>{t("projects.creationAssistantHelp")}</p>
        </header>
        <div className="project-assistant-creation-examples">
          <p>{t("projects.creationExampleLabel")}</p>
          <ul>
            <li>{t("projects.creationExampleResearch")}</li>
            <li>{t("projects.creationExamplePresentation")}</li>
          </ul>
        </div>
        <div ref={composer} className="project-assistant-creation-composer">{children}</div>
        {status && <div className="project-assistant-creation-status">{status}</div>}
      </section>
    </PageShell>
  );
}
