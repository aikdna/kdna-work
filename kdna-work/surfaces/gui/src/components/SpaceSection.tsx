// SpaceSection — the rail's "where does this session work" section (owner ask 2026-08-08).
// The app owns a BASE SPACE (`~/.kdnawork`): state (memory/config) + per-conversation
// working dirs under sessions/. Until the user specifies a workspace folder, the section
// shows the base space as the session's DEFAULT space (each conversation gets its own
// folder inside it automatically). Specifying a folder makes it the session's WORKSPACE
// (the base space retires to the system layer) and the section shows only user-chosen
// folders. One collapsible rail section, first in the rail.

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getSettings } from "../api";
import { useRoots } from "../useRoots";
import { baseName } from "../paths";
import { AddFolderForm } from "./AddFolderForm";
import { Icon } from "./Icon";
import { RootRow } from "./RootRow";

export function SpaceSection({
  sessionId,
  projectScoped,
  workspace,
  openKey = 0,
  locked = false,
}: {
  sessionId: string;
  // Project-scoped (code-family) sessions summarize the folder NAME, not a count.
  projectScoped?: boolean;
  workspace?: string;
  // Bumped by deep links ("Start working", folder gates) → expand + scroll here.
  openKey?: number;
  // The conversation has started — folders are part of its context and can't be removed
  // (the × is disabled; the backend enforces the same rule).
  locked?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  const { roots, busy: rootsBusy, error: rootsError, addRoot, toggleAccess, removeRoot } =
    useRoots(sessionId, open ? 1 : 0);
  const rootEl = useRef<HTMLElement | null>(null);
  const [addingFolder, setAddingFolder] = useState(false);
  const [baseSpace, setBaseSpace] = useState("");

  // The base space path (~/.kdnawork) comes from settings — the base-mode row is
  // informational and must never drift from the server's answer.
  useEffect(() => {
    getSettings()
      .then((s) => s?.base_space && setBaseSpace(s.base_space))
      .catch(() => {});
  }, []);

  // Deep link: expand + scroll into view. A key present at MOUNT counts too — the deep link
  // that opens the panel must land on an expanded folder scope, not on a collapsed one.
  const seenKey = useRef(0);
  useEffect(() => {
    if (openKey === seenKey.current) return;
    seenKey.current = openKey;
    setOpen(true);
    setTimeout(() => rootEl.current?.scrollIntoView({ block: "nearest" }), 30);
  }, [openKey]);

  // Base mode = no user-specified workspace; the session works inside its auto-provisioned
  // scratch dir under the base space. A session whose workspace is STILL the default space
  // but has added extras shows the default-space row alongside them.
  const baseMode = roots.length === 0;
  const defaultSpaceVisible = !baseMode && !roots.some((r) => r.primary);
  const summary = projectScoped
    ? baseName(workspace || roots.find((r) => r.primary)?.path || "") || null
    : baseMode || defaultSpaceVisible
      ? t("access.baseSpace")
      : t("access.folderCount", { count: roots.length });

  return (
    <section className="rail-section" ref={rootEl} data-testid="space-section">
      <div className="rail-section-head">
        <button className="rail-section-toggle" onClick={() => setOpen((v) => !v)} data-testid="space-toggle">
          <Icon name={open ? "chevronDown" : "chevronRight"} size={14} className="rail-chev" />
          <span>{t("rail.space")}</span>
          <span
            className="ml-auto min-w-0 truncate text-caption font-normal text-faint"
            data-testid="space-summary"
            title={summary || undefined}
          >
            {summary}
          </span>
        </button>
      </div>
      {open && (
        <div className="rail-section-body" role="region" aria-label={t("rail.space")}>
          {baseMode || defaultSpaceVisible ? (
            <div data-testid="space-base">
              <div className="root-row">
                <Icon name="folder" size={14} className="root-ico" />
                <span className="root-text" title={baseSpace}>
                  <span className="root-label">{t("access.baseSpace")}</span>
                  <span className="root-path">{baseSpace}</span>
                </span>
              </div>
              {baseMode && (
                <p className="text-caption text-faint mt-1 leading-snug" data-testid="space-base-hint">
                  {t("access.baseSpaceHint")}
                </p>
              )}
            </div>
          ) : null}
          {roots.length > 0 && (
            <div className="-mx-1.5">
              {roots.map((r) => (
                <RootRow
                  key={r.path}
                  root={r}
                  busy={rootsBusy}
                  // No primary/secondary: all folders are peers, in add order (owner ask
                  // 2026-08-08) — every row carries its own RO/RW toggle and remove.
                  flat
                  locked={locked}
                  onToggle={toggleAccess}
                  onRemove={removeRoot}
                />
              ))}
            </div>
          )}
          {addingFolder ? (
            <div className="mt-1.5">
              <AddFolderForm
                onAdd={addRoot}
                busy={rootsBusy}
                startOpen
                onDismiss={() => setAddingFolder(false)}
              />
            </div>
          ) : (
            <button
              className="mt-1 text-caption text-accent hover:underline text-left"
              onClick={() => setAddingFolder(true)}
            >
              {baseMode ? t("access.specifyWorkspace") : t("access.giveFolder")}
            </button>
          )}
          {rootsError && <div className="roots-err">{rootsError}</div>}
        </div>
      )}
    </section>
  );
}
