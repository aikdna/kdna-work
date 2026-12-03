import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { wallOpenBrowser, type AccountRegion } from "../api";
import { isTauri } from "../tauri";

/** Native builds open account pages through the sidecar's bounded allowlist. */
export function AccountBrowserLink({ href, destination, region, lang, attemptId, className, children }: {
  href?: string; destination: Parameters<typeof wallOpenBrowser>[0]; region: AccountRegion;
  lang: "zh" | "en"; attemptId?: string; className?: string; children: ReactNode;
}) {
  const { t } = useTranslation();
  const [failed, setFailed] = useState(false);
  const hasAbsoluteHref = Boolean(href && /^https?:\/\//i.test(href));
  return <><a className={className} href={href || "#"} target={hasAbsoluteHref ? "_blank" : undefined} rel={hasAbsoluteHref ? "noreferrer" : undefined} onClick={event => {
    if (!isTauri() && hasAbsoluteHref) return;
    event.preventDefault(); setFailed(false);
    void wallOpenBrowser(destination, region, lang, attemptId).then(out => {
      if (!out?.ok || !out.browser_opened) setFailed(true);
    }).catch(() => setFailed(true));
  }}>{children}</a>{failed && <span role="alert" className="text-caption text-danger">{t("wall.browserOpenFailed")}</span>}</>;
}
