import { PageTitle } from "./PageShell";
import { useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useEffect } from "react";
import {
  createSkill,
  deleteSkill,
  listSkills,
  revealSkill,
  stageSkillUpload,
  confirmSkillUpload,
  updateSkill,
  type SkillRow,
  type SkillUploadPreview,
} from "../api";
import { Icon } from "./Icon";
import { AsyncNote } from "./AsyncState";

// Settings ▸ Skills (SKILLS-SPEC §5/§6) — the management home: the LIST is the page; every
// add-surface appears only when summoned from the single "Add skill" menu (the three doors:
// write form / import / start-a-conversation). Everything a user creates here is GLOBAL —
// "skills are things your worker knows everywhere". Creation-by-AI is a CONVERSATION (the
// menu's third door starts one; the worker proposes via save_skill) — there is no
// in-Settings drafting and no description box: the composer is where you describe it.
// Persona-bundled skills arrive with personas (§10), managed on the persona page, not here.

const CARD = "rounded-tokcard border border-line bg-panel";
const FIELD_LABEL = "text-caption font-medium text-ink";
const INPUT =
  "w-full min-w-0 px-3 py-2 rounded-lg border border-line bg-paper text-body text-ink outline-none focus:border-accent";
const BTN_ACCENT =
  "text-caption px-3 py-2 rounded-lg bg-accent text-white shrink-0 disabled:opacity-40";
const BTN_BORDERED =
  "text-caption px-3 py-2 rounded-lg border border-line bg-paper hover:border-lineStrong shrink-0";
const BADGE =
  "text-caption px-2 py-0.5 rounded-full border border-line bg-paper text-muted max-w-full break-words";
// G4 ①: the lifecycle badge reuses the same pill shape as the source badge, and the one state
// that has a consequence the person must act on (the curator will move the folder) gets the warn
// tone the rest of this file already uses. No new token, no second visual language.
const BADGE_WARN =
  "text-caption px-2 py-0.5 rounded-full border border-warnInk/20 bg-warnSoft/70 text-warnInk shrink-0";

//: The curator's states as labels. Only the states the curator actually emits are mapped: an
//: unknown status renders nothing rather than inventing copy for it.
const LIFECYCLE_LABEL: Record<string, string> = {
  active: "skills.lifecycleActive",
  stale: "skills.lifecycleStale",
  pinned: "skills.lifecyclePinned",
  archived: "skills.lifecycleArchived",
};

type Editor = {
  mode: "new" | "edit";
  name: string;
  description: string;
  instructions: string;
};

const emptyEditor = (): Editor => ({
  mode: "new",
  name: "",
  description: "",
  instructions: "",
});

async function fileToB64(file: File): Promise<string> {
  // FileReader fallback: File.arrayBuffer is missing in some webviews (and jsdom).
  const buf =
    typeof file.arrayBuffer === "function"
      ? await file.arrayBuffer()
      : await new Promise<ArrayBuffer>((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve(r.result as ArrayBuffer);
          r.onerror = () => reject(r.error);
          r.readAsArrayBuffer(file);
        });
  const bytes = new Uint8Array(buf);
  let bin = "";
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    bin += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
  }
  return btoa(bin);
}

export function SkillsTab({
  onCreateSkill,
}: {
  // The doorway (SKILLS-SPEC §5.2): starts a new conversation with the description
  // prefilled in the composer — the worker builds the skill and proposes it via save_skill.
  onCreateSkill?: (description: string) => void;
}) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<SkillRow[]>([]);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [upload, setUpload] = useState<SkillUploadPreview | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const addTrigger = useRef<HTMLButtonElement>(null);
  const addChoicesId = useId();
  const closeAddChoices = () => { setAddOpen(false); addTrigger.current?.focus(); };
  const [armedDelete, setArmedDelete] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [listReady, setListReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [readError, setReadError] = useState(false);
  const readEpoch = useRef(0);
  // The state-change callout (SKILLS-SPEC §4.1 #2): name-first so the user knows WHICH
  // skill, and visually distinct so it can't be skimmed past (tester ask 2026-07-27).
  const [notice, setNotice] = useState<{ name: string; text: string; tone: "ok" | "warn" } | null>(
    null,
  );
  const fileInput = useRef<HTMLInputElement>(null);

  // Confirmation copy (SKILLS-SPEC §4.1 #2): name-first, outcome + remedy only, in words a
  // person already owns — now / everywhere / off / start a new one. Never mechanism ("the
  // model will be told…") or engineering timing ("from the next message") — owner-driver
  // review rounds, 2026-07-27. The engine countermands disabled-but-loaded skills silently;
  // the copy promises only the guaranteed part.
  const CONFIRMATION = t("skills.availableNotice");
  const OFF_NOTE = t("skills.disabledNotice");
  const DELETE_NOTE = t("skills.deletedNotice");

  const refresh = async () => {
    const epoch = ++readEpoch.current;
    setLoading(true);
    setReadError(false);
    try {
      const next = await listSkills();
      if (epoch !== readEpoch.current) return;
      setRows(next);
      setListReady(true);
    } catch {
      if (epoch === readEpoch.current) setReadError(true);
    } finally {
      if (epoch === readEpoch.current) setLoading(false);
    }
  };
  useEffect(() => {
    void refresh();
    return () => { readEpoch.current++; };
  }, []);

  const fail = (res: { ok?: boolean; error?: string }) => {
    setNotice(null);
    if (res.ok !== true) {
      setError(res.error || t("skills.errorGeneric"));
      return true;
    }
    setError("");
    return false;
  };
  const actionFailed = () => {
    setNotice(null);
    setError(t("skills.errorGeneric"));
  };

  const save = async () => {
    if (!editor) return;
    try {
      const res =
        editor.mode === "new"
          ? await createSkill({
              name: editor.name.trim(),
              description: editor.description.trim(),
              instructions: editor.instructions,
            })
          : await updateSkill(editor.name, {
              description: editor.description.trim(),
              instructions: editor.instructions,
            });
      if (fail(res)) return;
      setEditor(null);
      if (editor.mode === "new")
        setNotice({ name: editor.name.trim(), text: CONFIRMATION, tone: "ok" });
      void refresh();
    } catch { actionFailed(); }
  };

  const onPickFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      const res = await stageSkillUpload(await fileToB64(file), file.name);
      if (fail(res)) return;
      setUpload(res);
    } catch { actionFailed(); }
  };

  const confirmUpload = async () => {
    if (!upload?.token) return;
    try {
      const res = await confirmSkillUpload(upload.token);
      if (fail(res)) return;
      setUpload(null);
      setNotice({ name: upload.name || t("skills.skillFallback"), text: CONFIRMATION, tone: "ok" });
      void refresh();
    } catch { actionFailed(); }
  };

  const remove = async (row: SkillRow) => {
    if (armedDelete !== row.name) {
      setArmedDelete(row.name);
      return;
    }
    setArmedDelete(null);
    try {
      const res = await deleteSkill(row.name);
      if (fail(res)) return;
      setNotice({ name: row.name, text: DELETE_NOTE, tone: "warn" });
      void refresh();
    } catch { actionFailed(); }
  };

  return (
    <section>
      <div className="flex flex-wrap items-start justify-between gap-3 mb-4">
        <div className="min-w-0 flex-1 basis-60">
          <PageTitle>{t("shell.settingsSkills")}</PageTitle>
          <p className="text-caption text-muted mt-1 leading-relaxed">
            {t("skills.sub")}
          </p>
        </div>
        {/* One add-action, three doors behind it (SKILLS-SPEC §5): the list is the page. */}
        <div className="relative shrink-0"
          onKeyDown={event => {
            if (addOpen && event.key === "Escape") {
              event.preventDefault(); event.stopPropagation(); closeAddChoices();
            }
          }}
          onBlurCapture={event => {
            if (addOpen && !event.currentTarget.contains(event.relatedTarget as Node | null)) setAddOpen(false);
          }}>
          <button
            ref={addTrigger}
            className={BTN_ACCENT}
            aria-expanded={addOpen}
            aria-controls={addOpen ? addChoicesId : undefined}
            onClick={() => setAddOpen((v) => !v)}
          >
            <span className="inline-flex items-center gap-1.5">
              <Icon name="plus" size={13} /> {t("skills.add")}
            </span>
          </button>
          {addOpen ? (
            <>
              <div className="fixed inset-0 z-10" onClick={closeAddChoices} />
              <div
                id={addChoicesId} role="group" aria-label={t("skills.add")}
                className="absolute right-0 top-full mt-1.5 w-80 max-w-[calc(100vw-32px)] rounded-tokcard border border-line bg-panel shadow-xl z-20 p-1.5"
              >
                <button
                  className="w-full text-left px-3 py-2 rounded-lg hover:bg-paper"
                  onClick={() => {
                    closeAddChoices();
                    setEditor(emptyEditor());
                  }}
                >
                  <div className="text-body font-medium">{t("skills.writeMyself")}</div>
                  <div className="text-caption text-muted">
                    {t("skills.writeMyselfHelp")}
                  </div>
                </button>
                <button
                  className="w-full text-left px-3 py-2 rounded-lg hover:bg-paper"
                  onClick={() => {
                    closeAddChoices();
                    fileInput.current?.click();
                  }}
                >
                  <div className="text-body font-medium">{t("skills.importFile")}</div>
                  <div className="text-caption text-muted">
                    {t("skills.importFileHelp")}
                  </div>
                </button>
                <button
                  className="w-full text-left px-3 py-2 rounded-lg hover:bg-paper disabled:opacity-40"
                  disabled={!onCreateSkill}
                  onClick={() => {
                    closeAddChoices();
                    onCreateSkill?.("");
                  }}
                >
                  <div className="text-body font-medium">{t("skills.createWith")}</div>
                  <div className="text-caption text-muted">
                    {t("skills.createWithHelp")}
                  </div>
                </button>
              </div>
            </>
          ) : null}
        </div>
      </div>
      <input
        ref={fileInput}
        type="file"
        accept=".zip,.md"
        className="hidden"
        aria-label={t("skills.upload")}
        onChange={(e) => {
          onPickFile(e.target.files?.[0]);
          e.target.value = "";
        }}
      />

      {error ? (
        <div className="text-caption text-red-500 mb-3" role="alert">
          {error}
        </div>
      ) : null}
      {notice ? (
        <div
          role="status"
          className={
            "mb-3 flex items-start gap-2 rounded-lg border px-3 py-2 text-caption " +
            (notice.tone === "ok"
              ? "bg-tealSoft/70 text-tealInk border-tealInk/20"
              : "bg-warnSoft/70 text-warnInk border-warnInk/20")
          }
        >
          <span className="min-w-0 break-words">
            <b>{notice.name}</b> {notice.text}
          </span>
          <button
            className="ml-auto shrink-0 opacity-60 hover:opacity-100"
            aria-label={t("common.dismiss")}
            onClick={() => setNotice(null)}
          >
            ✕
          </button>
        </div>
      ) : null}

      {upload ? (
        <div className={`${CARD} p-4 mb-4`}>
          <div className="text-body font-medium mb-1">{t("skills.reviewInstall")}</div>
          <p className="text-caption text-muted mb-3">
            {t("skills.reviewInstallHelp")}
          </p>
          <div className="text-body mb-1 break-words">
            <span className="font-medium">{upload.name}</span>
            <span className="text-muted"> — {upload.description || t("skills.noDescription")}</span>
          </div>
          <pre className="text-caption bg-paper border border-line rounded-lg p-3 whitespace-pre-wrap break-words max-h-64 overflow-y-auto mb-2">
            {upload.instructions}
          </pre>
          {upload.files?.length ? (
            <div className="text-caption text-muted mb-2 break-words">
              {t("skills.bundledFiles", { files: upload.files.join(", ") })}
            </div>
          ) : null}
          <div className="flex flex-wrap gap-2 mt-3">
            <button className={BTN_ACCENT} onClick={confirmUpload}>
              {t("skills.install")}
            </button>
            <button className={BTN_BORDERED} onClick={() => setUpload(null)}>
              {t("common.cancel")}
            </button>
          </div>
        </div>
      ) : null}

      {editor ? (
        <div className={`${CARD} p-4 mb-4`}>
          <div className="text-body font-medium mb-3 break-words">
            {editor.mode === "new" ? t("skills.new") : t("skills.edit", { name: editor.name })}
          </div>
          <label className={FIELD_LABEL} htmlFor="skill-name">
            {t("skills.fieldName")}
          </label>
          <input
            id="skill-name"
            className={`${INPUT} mt-1 mb-3`}
            value={editor.name}
            disabled={editor.mode === "edit"}
            placeholder={t("skills.namePlaceholder")}
            onChange={(e) => setEditor({ ...editor, name: e.target.value })}
          />
          <label className={FIELD_LABEL} htmlFor="skill-desc">
            {t("skills.fieldDescription")}
          </label>
          <input
            id="skill-desc"
            className={`${INPUT} mt-1 mb-3`}
            value={editor.description}
            placeholder={t("skills.whenPlaceholder")}
            onChange={(e) => setEditor({ ...editor, description: e.target.value })}
          />
          <label className={FIELD_LABEL} htmlFor="skill-instructions">
            {t("skills.fieldInstructions")}
          </label>
          <textarea
            id="skill-instructions"
            className={`${INPUT} mt-1 mb-3 min-h-[140px] font-mono`}
            value={editor.instructions}
            placeholder={t("skills.instructionsPlaceholder")}
            onChange={(e) => setEditor({ ...editor, instructions: e.target.value })}
          />
          <div className="flex flex-wrap gap-2 mt-3">
            <button
              className={BTN_ACCENT}
              disabled={!editor.name.trim() || !editor.instructions.trim()}
              onClick={save}
            >
              {t("skills.save")}
            </button>
            <button className={BTN_BORDERED} onClick={() => setEditor(null)}>
              {t("common.cancel")}
            </button>
          </div>
        </div>
      ) : null}

      <div className={`${CARD} divide-y divide-line`} aria-busy={loading}>
        {loading && <div className="p-4"><AsyncNote kind="loading" testId="skills-loading" /></div>}
        {readError && <div className="p-4"><AsyncNote kind="error" text={t(listReady ? "skills.refreshFailed" : "skills.readFailed")} onRetry={refresh} testId="skills-read-error" /></div>}
        {listReady && !loading && !readError && rows.length === 0 && !editor ? (
          <div className="py-10 px-6 flex flex-col items-center text-center gap-3">
            <span className="page-empty-stage-icon" aria-hidden="true">
              <Icon name="wrench" size={20} />
            </span>
            <p className="text-body text-muted max-w-md">
              {t("skills.emptyPre")}<b>{t("skills.add")}</b>{t("skills.emptyPost")}
            </p>
          </div>
        ) : null}
        {rows.map((row) => (
          <div key={row.name} className="flex flex-wrap items-center gap-3 px-4 py-3">
            <div className="flex-1 min-w-0 basis-60">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`max-w-full break-words text-body font-medium ${row.enabled ? "" : "text-muted"}`}>
                  {row.name}
                </span>
                {row.source !== "local" ? <span className={BADGE}>{row.source === "uploaded" ? t("skills.sourceUploaded") : row.source}</span> : null}
                {/* G4 ①: the curator's own lifecycle, on the row. It has always computed these
                    numbers (status by the configured windows, use count, age) and moved a folder
                    into the archive when the window passed — this is the first place a person can
                    see which skill is drifting BEFORE it moves. */}
                {row.lifecycle?.status && LIFECYCLE_LABEL[row.lifecycle.status] ? (
                  <span
                    className={BADGE}
                    title={t("skills.lifecycleWindow", {
                      stale: row.lifecycle.stale_after_days,
                      archive: row.lifecycle.archive_after_days,
                    })}
                  >
                    {t(LIFECYCLE_LABEL[row.lifecycle.status])}
                  </span>
                ) : null}
                {row.lifecycle?.archive_due ? (
                  <span className={BADGE_WARN} title={t("skills.lifecycleWindow", {
                    stale: row.lifecycle.stale_after_days,
                    archive: row.lifecycle.archive_after_days,
                  })}>
                    {t("skills.lifecycleArchiveDue")}
                  </span>
                ) : null}
                {/* §6: a rich skill must not look identical to a one-file one. Styled as a
                    chip with a folder icon so it READS as clickable (live drive: plain
                    text hid the affordance). */}
                {row.files ? (
                  <button
                    className="inline-flex items-center gap-1 text-caption px-1.5 py-0.5 rounded-md border border-line bg-paper text-muted hover:text-ink hover:border-lineStrong shrink-0"
                    title={t("rail.showInFolder")}
                    onClick={() => revealSkill(row.name).then(fail).catch(actionFailed)}
                  >
                    <Icon name="folder" size={11} /> {t("skills.fileCount", { count: row.files })}
                  </button>
                ) : null}
              </div>
              {/* Full description, wrapping — a skill's one-liner is its menu entry; cutting
                  it mid-word hid what the skill does (live drive). */}
              <div className="text-caption text-muted leading-relaxed break-words">{row.description}</div>
              {row.lifecycle?.status ? (
                <div className="text-caption text-muted leading-relaxed">
                  {row.lifecycle.use_count
                    ? t("skills.lifecycleUsed", { count: row.lifecycle.use_count })
                    : t("skills.lifecycleNeverUsed")}
                  {typeof row.lifecycle.age_days === "number"
                    ? ` · ${t("skills.lifecycleAge", { days: row.lifecycle.age_days })}`
                    : ""}
                </div>
              ) : null}
            </div>
            <div className="ml-auto flex max-w-full flex-wrap items-center justify-end gap-2">
              <button
                className={BTN_BORDERED}
                title={t("common.edit")}
                onClick={() =>
                  setEditor({
                    mode: "edit",
                    name: row.name,
                    description: row.description,
                    instructions: row.instructions,
                  })
                }
              >
                <Icon name="pencil" size={13} />
              </button>
              <button
                className={BTN_BORDERED}
                aria-label={t(armedDelete === row.name ? "skills.confirmDeleteNamed" : "skills.deleteNamed", { name: row.name })}
                onClick={() => remove(row)}
                onBlur={() => setArmedDelete(null)}
              >
                {armedDelete === row.name ? t("skills.confirmDelete") : <Icon name="trash" size={13} />}
              </button>
              <label className="inline-flex shrink-0 items-center gap-1.5 text-caption text-muted">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label={t("skills.enableNamed", { name: row.name })}
                  checked={row.enabled}
                  onChange={(e) => {
                    const on = e.target.checked;
                    updateSkill(row.name, { enabled: on }).then((res) => {
                      if (!fail(res))
                        setNotice({
                          name: row.name,
                          text: on ? CONFIRMATION : OFF_NOTE,
                          tone: on ? "ok" : "warn",
                        });
                      void refresh();
                    }).catch(actionFailed);
                  }}
                />
                {t(row.enabled ? "skills.enabled" : "skills.disabled")}
              </label>
            </div>
          </div>
        ))}
      </div>

    </section>
  );
}
