import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getRecentWorkspaces, openWorkspace, type RecentWorkspace } from "../api";
import { usableSpaces } from "../recentSpaces";
import { chooseFolder } from "../tauri";
import { usePanelDialog } from "../usePanelDialog";

// The mandatory workspace picker for project-scoped personas. Deliberately no
// "switch persona" escape hatch: if a persona needs a folder, the choice here is
// pick one or cancel — offering Chat as an exit undermined the persona the user
// just chose (owner call, 2026-07-03).
interface Props {
  onChoose: (path: string, branch?: string | null) => void;
  onCancel?: () => void; // present when changing folder mid-session
  create?: boolean; // "New project" mode: create the folder if missing
  selectOnly?: boolean; // The caller validates the chosen folder without adopting a conversation default.
}

export function FolderGate({ onChoose, onCancel, create, selectOnly = false }: Props) {
  const { t } = useTranslation();
  const [recents, setRecents] = useState<RecentWorkspace[]>([]);
  const [path, setPath] = useState("");
  const [error, setError] = useState("");
  const dialog = useRef<HTMLDivElement>(null);
  const headingId = useId();
  const active = useRef(true);
  const picking = useRef(false);
  usePanelDialog(dialog, selectOnly, headingId, () => onCancel?.());

  useEffect(() => {
    // "最近使用" lists folders the user can actually re-open: deleted paths and OS temp dirs
    // are filtered out (D5, 2026-09-16) rather than offered as broken rows.
    active.current = true;
    getRecentWorkspaces().then((all) => {
      if (active.current) setRecents(usableSpaces(all));
    }).catch(() => {});
    return () => { active.current = false; };
  }, []);

  const open = async (p: string, doCreate = false) => {
    if (!p.trim() || !active.current) return;
    setError("");
    if (selectOnly) {
      onChoose(p);
      return;
    }
    const res = await openWorkspace(p.trim(), doCreate);
    if (!active.current) return;
    if (res.ok) onChoose(res.path, res.git_branch);
    else setError(res.error || t("access.gateError"));
  };

  const browse = async () => {
    if (picking.current) return;
    picking.current = true;
    setError("");
    try {
      const picked = await chooseFolder(selectOnly);
      if (active.current && picked) {
        setPath(picked);
        void open(picked, create);
      }
    } catch {
      if (active.current) setError(t("access.gateError"));
    } finally {
      picking.current = false;
    }
  };

  return (
    <div className="gate-overlay">
      <div className="gate" ref={dialog} role={selectOnly ? "dialog" : undefined}
        aria-modal={selectOnly || undefined} aria-labelledby={selectOnly ? headingId : undefined}
        tabIndex={selectOnly ? -1 : undefined}>
        <div className="gate-mark">✦</div>
        <h2 id={headingId}>{selectOnly ? t("tasks.createWorkspaceLabel")
          : create ? t("access.gateNewProject") : t("access.gateChooseFolder")}</h2>
        <p className="gate-sub">
          {selectOnly ? t("tasks.createWorkspacePrompt") : create
            ? t("access.gateSubCreate")
            : t("access.gateSubChoose")}
        </p>

        <div className="gate-input">
          <input
            placeholder={t("access.gatePathPlaceholder")}
            aria-label={selectOnly ? t("tasks.createWorkspacePath") : undefined}
            data-testid={selectOnly ? "task-workspace-path" : undefined}
            value={path}
            onChange={(e) => setPath(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && open(path.trim(), create)}
            autoFocus={!selectOnly}
          />
          <button className="btn" onClick={browse} title={t("access.gatePickFolder")}
            data-testid={selectOnly ? "task-workspace-browse" : undefined}>
            {t("access.gateBrowse")}
          </button>
          <button className="btn primary" onClick={() => open(path.trim(), create)} disabled={!path.trim()}
            data-testid={selectOnly ? "task-workspace-select" : undefined}>
            {selectOnly ? t("tasks.createWorkspaceUse") : create ? t("access.gateCreate") : t("access.gateOpen")}
          </button>
        </div>
        {error && <div className="gate-error">{error}</div>}

        {recents.length > 0 && (
          <>
            <div className="gate-label">{t("access.gateRecent")}</div>
            <div className="gate-recents">
              {recents.map((w) => (
                <button type="button" className="gate-recent w-full text-left" key={w.path} onClick={() => open(w.path)} title={w.path}>
                  <span className="folder">📁 {w.name}</span>
                  <span className="dim">{w.path}</span>
                </button>
              ))}
            </div>
          </>
        )}

        {onCancel && (
          <div className="gate-foot">
            <button className="btn gate-cancel" onClick={onCancel}
              data-testid={selectOnly ? "task-workspace-cancel" : undefined}>
              {t("common.cancel")}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
