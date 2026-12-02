import type { ReactNode } from "react";
import { Icon } from "./Icon";

// One titled block of the session side panel (judgment / progress / artifacts / access).
// Extracted from RightRail so every panel reuses the same chrome.
//
// Inside the side-panel TABS (D6 rev, 2026-09-16) the tab itself is the visibility control, so
// the chevron/toggle is only rendered when the caller supplies `onToggle`; without one the
// header is a plain title line that promises nothing it can't do.
export function RailSection({
  title,
  open = true,
  onToggle,
  children,
  action,
}: {
  title: string;
  open?: boolean;
  onToggle?: () => void;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <section className="rail-section">
      <div className="rail-section-head">
        {onToggle ? (
          <button className="rail-section-toggle" onClick={onToggle}>
            <Icon name={open ? "chevronDown" : "chevronRight"} size={14} className="rail-chev" />
            <span>{title}</span>
          </button>
        ) : (
          <span className="rail-section-toggle rail-section-title">{title}</span>
        )}
        {action}
      </div>
      {open && <div className="rail-section-body">{children}</div>}
    </section>
  );
}
