import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { setLanguage } from "../i18n";

// KDNA Reader 0.3.4 uses this shared KDNA mark and motion on its welcome page.
const rods = [
  [280.31332, 362.65886, 240, 235, 165],
  [473.78780, 427.44694, 765, 240, 171],
  [477.57547, 606.38564, 740, 760, 171],
] as const;
const orbit = Array.from({ length: 12 }, (_, index) => index * Math.PI / 6);
const coreX = 330;
const coreY = 520;
const radius = 62;
const duration = 4600;

function ease(from: number, to: number, elapsed: number) {
  const progress = Math.min(1, Math.max(0, (elapsed - from) / (to - from)));
  return progress * progress * (3 - 2 * progress);
}

function WelcomeMark({ animated = false }: { animated?: boolean }) {
  const { t } = useTranslation();
  const svgRef = useRef<SVGSVGElement>(null);
  const elapsed = useRef(0);
  const [playback, setPlayback] = useState<boolean | null>(null);
  const [reduced, setReduced] = useState(() => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false);
  const playing = playback ?? !reduced;

  useEffect(() => {
    if (!animated) return;
    const preference = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(preference?.matches ?? false);
    preference?.addEventListener?.("change", sync);
    return () => preference?.removeEventListener?.("change", sync);
  }, [animated]);

  useEffect(() => {
    const mark = svgRef.current;
    if (!animated || !mark) return;
    const core = mark.querySelector("[data-brand-core]");
    const ring = mark.querySelector(".work-welcome-ring");
    const dots = mark.querySelector(".work-welcome-dots");
    if (!core || !ring || !dots) return;
    const lines = mark.querySelectorAll("line");
    const particles = Array.from(dots.children);

    const draw = (time: number) => {
      const scattered = ease(120, 620, time) * (1 - ease(3300, 4020, time));
      const shift = 60 * ease(380, 1460, time) - 102 * ease(1460, 2800, time) + 42 * ease(2800, 3780, time);
      const x = coreX + shift;
      core.setAttribute("transform", `translate(${shift} 0)`);
      ring.setAttribute("opacity", String(1 - scattered));
      dots.setAttribute("opacity", String(scattered));
      rods.forEach(([x1, y1, x2, y2, inset], index) => {
        const dx = x2 - x;
        const dy = y2 - coreY;
        const length = Math.hypot(dx, dy);
        lines[index].setAttribute("x1", String(shift ? x + dx * inset / length : x1));
        lines[index].setAttribute("y1", String(shift ? coreY + dy * inset / length : y1));
      });
      if (scattered) {
        const phase = time * 2 * Math.PI / 2300;
        const size = .74 + .26 * scattered;
        particles.forEach((dot, index) => {
          dot.setAttribute("r", String((7.5 + 2.7 * Math.cos(orbit[index] - phase)) * size));
        });
      }
    };

    if (!playing) {
      if (playback === null) { elapsed.current = 0; draw(0); }
      return;
    }

    let frame: number | undefined;
    let lastFrame: number | undefined;
    let visible = false;
    const stop = () => {
      if (frame !== undefined) cancelAnimationFrame(frame);
      frame = undefined;
      lastFrame = undefined;
    };
    const tick = (now: number) => {
      elapsed.current = (elapsed.current + now - (lastFrame ?? now)) % duration;
      lastFrame = now;
      draw(elapsed.current);
      frame = requestAnimationFrame(tick);
    };
    const sync = () => {
      if (!visible || document.hidden) stop();
      else if (frame === undefined) frame = requestAnimationFrame(tick);
    };
    const observer = typeof IntersectionObserver === "function" ? new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      sync();
    }) : null;
    if (observer) observer.observe(mark);
    else visible = mark.getClientRects().length > 0;
    document.addEventListener("visibilitychange", sync);
    sync();
    return () => {
      stop();
      observer?.disconnect();
      document.removeEventListener("visibilitychange", sync);
    };
  }, [animated, playback, playing]);

  const mark = <svg ref={svgRef} viewBox="170 165 665 665" aria-hidden="true" fill="none" stroke="currentColor">
    <g strokeWidth="70" strokeLinecap="round">
      {rods.map(([x1, y1, x2, y2]) => <line key={x2} x1={x1} y1={y1} x2={x2} y2={y2} />)}
    </g>
    <g data-brand-core>
      <circle className="work-welcome-ring" cx={coreX} cy={coreY} r={radius} strokeWidth="26" />
      {animated && <g className="work-welcome-dots" stroke="none" opacity="0">
        {orbit.map(angle => <circle key={angle} cx={coreX + radius * Math.cos(angle)}
          cy={coreY + radius * Math.sin(angle)} r="0" />)}
      </g>}
    </g>
  </svg>;

  if (!animated) return mark;
  return <div className="work-welcome-art">
    {mark}
    <div className="work-welcome-art-caption">
      <span aria-hidden="true">{t("wall.welcomeCaption")}</span>
      <button type="button" onClick={() => setPlayback(!playing)}>
        {t(playing ? "wall.pauseAnimation" : "wall.playAnimation")}
      </button>
    </div>
  </div>;
}

export function WorkWelcome({
  onChoose,
  onConnectPhone,
  onRescue,
  onSkipLocal,
  cloudSignInEnabled = true,
}: {
  onChoose: (mode: "signup" | "login") => void;
  onConnectPhone?: () => void;
  onRescue: () => void;
  onSkipLocal?: () => void;
  cloudSignInEnabled?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.resolvedLanguage || i18n.language || "en").toLowerCase().startsWith("zh") ? "zh" : "en";
  const otherLang = lang === "zh" ? "en" : "zh";
  const cloudGated = cloudSignInEnabled === false;
  return <section className="work-welcome" aria-labelledby="work-welcome-title" lang={lang}>
    <div className="work-welcome-topbar">
      <div className="work-welcome-brand"><WelcomeMark /><strong>{t("wall.welcomeBrand")}</strong></div>
      <button
        type="button"
        className="work-welcome-lang"
        data-testid="welcome-lang-toggle"
        onClick={() => setLanguage(otherLang)}
      >
        {t("wall.welcomeLangToggle")}
      </button>
    </div>
    <div className="work-welcome-main">
      <div className="work-welcome-copy">
        <h1 id="work-welcome-title">
          <span>{t("wall.welcomeHeadlineFirst")}</span>
          <span>{t("wall.welcomeHeadlineSecond")}</span>
        </h1>
        <p>{t("wall.welcomeIntro")}</p>
        {onSkipLocal && <p className="work-welcome-account-note" data-testid="welcome-account-note">{t("wall.welcomeAccountNote")}</p>}
        <div className="work-welcome-actions">
          {onSkipLocal && (
            <button
              type="button"
              className={cloudGated ? "is-primary" : "work-welcome-skip"}
              data-testid="auth-entry-skip-local"
              onClick={onSkipLocal}
            >
              {t("wall.welcomeSkipLocal")}
            </button>
          )}
          {!cloudGated && (
            <>
              <button
                type="button"
                className="is-primary"
                aria-haspopup="dialog"
                aria-describedby="work-welcome-registration-note"
                data-testid="auth-entry-signup"
                onClick={() => onChoose("signup")}
              >
                {t("wall.welcomeSignup")}
              </button>
              <button
                type="button"
                aria-haspopup="dialog"
                data-testid="auth-entry-login"
                onClick={() => onChoose("login")}
              >
                {t("wall.welcomeLogin")}
              </button>
            </>
          )}
        </div>
        {cloudGated ? (
          <p className="work-welcome-gated-note" role="status" data-testid="welcome-cloud-gated-note">
            {t("wall.welcomeCloudGated")}
          </p>
        ) : (
          <p className="work-welcome-account-note" id="work-welcome-registration-note" data-testid="welcome-registration-note">
            {t("wall.welcomeRegistrationNote")}
          </p>
        )}
        {!cloudGated && onConnectPhone && (
          <details className="work-welcome-phone" data-testid="welcome-connect-phone">
            <summary className="work-welcome-rescue">{t("mobilePairing.connectPhone")}</summary>
            <p className="work-welcome-account-note">{t("wall.welcomePhoneDesc")}</p>
            <button type="button" className="work-welcome-rescue" aria-haspopup="dialog" onClick={onConnectPhone}>
              {t("wall.welcomePhoneSignIn")}
            </button>
          </details>
        )}
        <button type="button" className="work-welcome-rescue" onClick={onRescue}>{t("wall.rescue")}</button>
      </div>
      <WelcomeMark animated />
    </div>
  </section>;
}
