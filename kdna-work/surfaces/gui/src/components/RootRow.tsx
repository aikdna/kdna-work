import { useTranslation } from "react-i18next";
import type { RootInfo } from "../api";
import { Icon } from "./Icon";
import { baseName } from "../paths";

// One directory row, shared by the Space section and the session start panel. In `flat` mode
// (Space section, owner ask 2026-08-08) every folder is equal: no primary/main chrome, no
// branch chip, the RO/RW toggle and the remove button are available on every row.
export function RootRow({
  root,
  busy,
  scratchPrimary,
  branch,
  flat = false,
  locked = false,
  onToggle,
  onRemove,
}: {
  root: RootInfo;
  busy?: boolean;
  scratchPrimary?: boolean;
  // The workspace's git branch — shown on the primary row (drawer's Working directories, §23).
  branch?: string | null;
  // Flat list: no primary/secondary distinction, all folders are peers.
  flat?: boolean;
  // The conversation has started — folders are part of its context and can't be removed.
  locked?: boolean;
  onToggle: (r: RootInfo) => void;
  onRemove: (path: string) => void;
}) {
  const { t } = useTranslation();
  const label = flat
    ? root.primary
      ? root.label || baseName(root.path)
      : root.label
    : root.primary
      ? scratchPrimary
        ? t("access.tempSpace")
        : baseName(root.path)
      : root.label;
  return (
    <div className={"root-row" + (root.exists ? "" : " missing")}>
      <Icon name="folder" size={14} className="root-ico" />
      <span className="root-text" title={root.path}>
        <span className="root-label">
          {label}
          {!flat && root.primary && !scratchPrimary && <span className="root-tag"> {t("access.mainTag")}</span>}
          {!flat && branch && (
            <span className="root-tag root-branch">
              {" "}
              <Icon name="branch" size={11} /> {branch}
            </span>
          )}
        </span>
        <span className="root-path">{root.path}</span>
      </span>
      {!root.exists && <span className="root-tag warn">{t("access.missing")}</span>}
      <button
        className={"root-access" + (root.writable ? " rw" : " ro")}
        onClick={() => onToggle(root)}
        disabled={busy || root.primary}
        title={
          root.primary
            ? t("access.workspaceAlwaysRw")
            : t("access.toggleRo")
        }
      >
        {root.writable ? t("access.readWrite") : t("access.readOnly")}
      </button>
      {(flat || !root.primary) && (
        <button
          className="root-x"
          onClick={() => onRemove(root.path)}
          disabled={busy || locked}
          title={locked ? t("access.removeLocked") : t("common.remove")}
          data-testid={locked ? "root-remove-locked" : undefined}
        >
          ×
        </button>
      )}
    </div>
  );
}
