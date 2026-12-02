import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import { getJourneyUi } from "../locales/kdnaJourneyUi";
import "./KdnaWelcomeHome.css";

export type KdnaWelcomeHomeProps = {
  onLibrary: () => void;
  onCreate: () => void;
  onExplore?: () => void;
  journeyNote?: string;
};

export function KdnaWelcomeHome({ onLibrary, onCreate, onExplore, journeyNote }: KdnaWelcomeHomeProps) {
  const { t, i18n } = useTranslation();
  return <section className="kdna-welcome" lang={i18n.language.startsWith("zh") ? "zh" : "en"} data-testid="kdna-welcome" aria-labelledby="kdna-welcome-heading">
    <header className="kdna-welcome-top">
      <div className="kdna-welcome-copy">
        <div className="kdna-welcome-art" aria-hidden="true">
          <LineIllustration name="judgment-co-create" className="kdna-welcome-illustration"/>
        </div>
      <h1 id="kdna-welcome-heading">{t("kdnaWelcome.titleLine1")}<br/><span>{t("kdnaWelcome.titleLine2")}</span></h1>
      <p className="kdna-welcome-lead">{t("kdnaWelcome.introduction")}</p>
      <nav className="kdna-welcome-actions" aria-label={t("kdnaWelcome.entries")}>
        <button type="button" className="kdna-welcome-primary" onClick={onLibrary} data-testid="kdna-home-library">{t("kdnaWelcome.manage")}<Icon name="chevronRight" size={16}/></button>
        <button type="button" className="kdna-welcome-secondary" onClick={onCreate} data-testid="kdna-home-create"><Icon name="plus" size={16}/>{t("kdnaWelcome.create")}</button>
      </nav>
      {(onExplore || journeyNote) && <div className="kdna-journey-resume">
        {onExplore && <button type="button" onClick={onExplore} data-testid="kdna-journey-resume">{getJourneyUi(i18n.language).continueJourney}<Icon name="chevronRight" size={13}/></button>}
        {journeyNote && <p role="status">{journeyNote}</p>}
      </div>}
      </div>
      <div className="kdna-welcome-brand" aria-hidden="true">
        <svg viewBox="170 165 665 665" fill="none" stroke="currentColor">
          <path d="M280.31332 362.65886L240 235M473.78780 427.44694L765 240M477.57547 606.38564L740 760" strokeWidth="70" strokeLinecap="round"/>
          <circle cx="330" cy="520" r="62" strokeWidth="26"/>
        </svg>
      </div>
    </header>
  </section>;
}
