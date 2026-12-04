import { useLayoutEffect, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

export function ProjectHomePanel({ onClose, children }: { onClose: () => void; children: ReactNode }) {
  const { t } = useTranslation();
  const panel = useRef<HTMLElement>(null);
  useLayoutEffect(() => { panel.current?.focus({ preventScroll: true }); }, []);
  return <aside id="project-home-panel" data-testid="project-home-panel" ref={panel} tabIndex={-1}
    className="project-home-panel" aria-label={t("projectHome.title")}
    onKeyDown={event=>{
      // React also bubbles portal events through this component. A confirmation
      // dialog or preview owns Escape when its focus is outside the panel.
      if (event.key !== "Escape" || event.defaultPrevented || !event.currentTarget.contains(event.target as Node)) return;
      event.preventDefault();
      event.stopPropagation();
      onClose();
    }}>
    {children}
  </aside>;
}
