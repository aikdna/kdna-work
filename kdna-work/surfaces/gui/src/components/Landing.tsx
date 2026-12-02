// The product's narrative surface: three-layer positioning:
//   layer 1 (display)  — 把你的标准、品味和红线装进 AI。
//   layer 2 (memory)   — 换模型，不换判断。
//   layer 3 (explain)  — what KDNA actually is, one paragraph.
// …and exactly ONE call to action: download KDNA Work, free. No second button,
// no competing link — hierarchy is the design.
//
// Mount rule (main.tsx): rendered when the URL hash is #/landing. The app at
// "/" is untouched, so the hermetic e2e suite (which visits "/") never sees
// this surface. The canvas is dark-first by design brief: .landing re-declares
// the dark palette on its root via the same tokens, independent of app theme.

import type { MouseEvent } from "react";
import { useTranslation } from "react-i18next";
import { getLanguage, setLanguage } from "../i18n";
import { isTauri, openExternal } from "../tauri";
import { Icon } from "./Icon";

/** Where the CTA points: the public GitHub Releases page for KDNA Work. */
export const KDNAWORK_DOWNLOAD_URL = "https://github.com/aikdna/kdna-work/releases/latest";

export function Landing() {
  const { t } = useTranslation();
  const lang = getLanguage();
  const other = lang === "zh" ? "en" : "zh";

  const onCta = (e: MouseEvent<HTMLAnchorElement>) => {
    if (isTauri()) {
      // Desktop shell: hand the URL to the system browser, keep the anchor semantics.
      e.preventDefault();
      openExternal(KDNAWORK_DOWNLOAD_URL);
    }
    // Plain web build: the anchor navigates (target=_blank) on its own.
  };

  return (
    <div className="landing landing-enter" data-testid="landing">
      <div className="landing-frame">
        {/* top bar — wordmark + a quiet language affordance (not a CTA) */}
        <header className="landing-top">
          <div className="brand-wordmark">
            <Icon name="logo" size={15} className="mark" /> kdna work
          </div>
          <button
            type="button"
            className="landing-top-tag"
            onClick={() => setLanguage(other)}
            data-testid="landing-lang"
          >
            {t("landing.langToggle")}
          </button>
        </header>

        {/* hero — the three layers, top to bottom, then the single CTA */}
        <section className="landing-hero" data-testid="landing-hero">
          <p className="landing-eyebrow">{t("landing.eyebrow")}</p>
          <h1 className="landing-headline" data-testid="landing-headline">
            {t("landing.headline")}
          </h1>
          <p className="landing-memory" data-testid="landing-memory">
            {t("landing.memory")}
          </p>
          <p className="landing-explain">{t("landing.explain")}</p>
          <a
            className="landing-cta"
            href={KDNAWORK_DOWNLOAD_URL}
            target="_blank"
            rel="noreferrer"
            onClick={onCta}
            data-testid="landing-cta"
          >
            {t("landing.cta")}
          </a>
          <p className="landing-cta-note">{t("landing.ctaNote")}</p>
        </section>

        {/* audience band — who this is for (masterplan B1: creators/consultants) */}
        <section className="landing-audience">
          <p className="landing-audience-title">{t("landing.audienceTitle")}</p>
          <p className="landing-audience-line">{t("landing.audienceLine")}</p>
        </section>

        <footer className="landing-foot">
          <p className="landing-foot-text">{t("landing.footerLocal")}</p>
          <p className="landing-foot-text">{t("landing.footerRights")}</p>
        </footer>
      </div>
    </div>
  );
}
