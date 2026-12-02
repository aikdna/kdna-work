import { useTranslation } from "react-i18next";
import { LineIllustration } from "./LineIllustration";

// The empty task starts with its illustration and heading. Task starters belong
// after the complete shared composer, where App renders TaskStarters.
export function SessionIntro() {
  const { t } = useTranslation();

  return (
    <div className="intro" data-testid="session-intro">
      <LineIllustration name="task-start" className="intro-task-illustration" />
      <div className="intro-lead">
        <h1 className="greeting">{t("intro.greeting")}</h1>
      </div>
    </div>
  );
}
