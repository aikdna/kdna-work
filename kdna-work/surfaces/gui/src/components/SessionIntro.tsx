import { useTranslation } from "react-i18next";
import { BrandMark } from "./BrandMark";

// Clean centered single-row hero for a fresh task: animated KDNA emblem + heading.
export function SessionIntro() {
  const { t } = useTranslation();

  return (
    <div className="intro" data-testid="session-intro">
      <div className="intro-brand-mark" aria-hidden="true">
        <BrandMark size={42} mode="ambient" variant="ink" cropped accentCore />
      </div>
      <div className="intro-lead">
        <h1 className="greeting">{t("intro.greeting")}</h1>
      </div>
    </div>
  );
}
