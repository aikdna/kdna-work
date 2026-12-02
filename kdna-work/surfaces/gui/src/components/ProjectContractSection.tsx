import {useEffect, useId, useRef, useState} from "react";
import type {FormEvent, KeyboardEvent} from "react";
import {useTranslation} from "react-i18next";
import {announceProjectsChanged, updateProjectContract} from "../api";
import type {ProjectContractPatch, ProjectDetail} from "../api";

type Project = ProjectDetail["project"];
type TaskDraft = {
  id: string;
  title: string;
  member: string;
  instructions: string;
  criteria: string;
  originalInstructions: string;
  originalCriteria: string;
};
type Draft = {
  revision: number;
  goal: string;
  criteria: string;
  originalGoal: string;
  originalCriteria: string;
  tasks: TaskDraft[];
};

const criteriaLines = (text: string) => text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);

function changedFields(draft: Draft): ProjectContractPatch | null {
  const tasks = draft.tasks.flatMap(task => {
    const instructions = task.instructions !== task.originalInstructions ? task.instructions : undefined;
    const criteria = task.criteria !== task.originalCriteria ? criteriaLines(task.criteria) : undefined;
    if (instructions === undefined && criteria === undefined) return [];
    return [{
      task_id: task.id,
      ...(instructions !== undefined ? {instructions} : {}),
      ...(criteria !== undefined ? {criteria} : {}),
    }];
  });
  const goal = draft.goal !== draft.originalGoal ? draft.goal : undefined;
  const criteria = draft.criteria !== draft.originalCriteria ? criteriaLines(draft.criteria) : undefined;
  if (goal === undefined && criteria === undefined && !tasks.length) return null;
  return {
    expected_revision: draft.revision,
    ...(goal !== undefined ? {goal} : {}),
    ...(criteria !== undefined ? {criteria} : {}),
    ...(tasks.length ? {tasks} : {}),
  };
}

export function ProjectContractSection({project, members, editable, busy}: {
  project: Project; members: ProjectDetail["members"]; editable: boolean; busy: boolean;
}) {
  const {t} = useTranslation();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [savedRevision, setSavedRevision] = useState<number | null>(null);
  const goalInput = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const errorMessage = useRef<HTMLParagraphElement>(null);
  const shouldReturnFocus = useRef(false);
  const submitting = useRef(false);
  const heading = useId();
  const revision = project.revision;
  const canEdit = editable && typeof revision === "number" && Number.isSafeInteger(revision) && revision >= 0;
  const stale = !!draft && (!canEdit || conflict || draft.revision !== revision);
  const patch = draft ? changedFields(draft) : null;
  const editing = draft !== null;

  useEffect(() => {
    if (editing) goalInput.current?.focus();
    else if (shouldReturnFocus.current) {
      editButton.current?.focus();
      shouldReturnFocus.current = false;
    }
  }, [editing]);
  useEffect(() => {
    if (stale || error) errorMessage.current?.focus();
  }, [stale, error]);

  function openEdit() {
    if (!canEdit) return;
    const criteria = (project.criteria ?? []).join("\n");
    const tasks = project.tasks.filter(task => task.can_edit_contract === true).map(task => {
      const taskCriteria = (task.criteria ?? []).join("\n");
      const instructions = task.instructions ?? "";
      return {
        id: task.id, title: task.title, member: members.find(member => member.id === task.assignee)?.name ?? "",
        instructions, criteria: taskCriteria, originalInstructions: instructions, originalCriteria: taskCriteria,
      };
    });
    setSavedRevision(null);
    setConflict(false);
    setError("");
    setDraft({revision, goal: project.goal, criteria, originalGoal: project.goal, originalCriteria: criteria, tasks});
  }

  function closeEdit() {
    shouldReturnFocus.current = true;
    setError("");
    setConflict(false);
    setDraft(null);
  }

  function editTask(id: string, field: "instructions" | "criteria", text: string) {
    setDraft(current => current && ({
      ...current,
      tasks: current.tasks.map(task => task.id === id ? {...task, [field]: text} : task),
    }));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!patch || stale || busy || submitting.current) return;
    submitting.current = true;
    setSaving(true);
    setError("");
    try {
      const result = await updateProjectContract(project.id, patch);
      if (result.ok) {
        setSavedRevision(result.revision);
        closeEdit();
        announceProjectsChanged();
      } else if (["project_revision_conflict", "project_contract_task_changed", "project_contract_closed"].includes(result.code ?? "")) {
        setConflict(true);
        announceProjectsChanged();
      } else {
        setError(t(result.code === "project_contract_invalid" ? "projectHome.contractInvalid" : "projectHome.contractFailed"));
      }
    } catch {
      setError(t("projectHome.contractFailed"));
    } finally {
      submitting.current = false;
      setSaving(false);
    }
  }

  function submitShortcut(event: KeyboardEvent<HTMLFormElement>) {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && (event.target instanceof HTMLTextAreaElement)) {
      event.preventDefault();
      event.currentTarget.requestSubmit();
    }
  }

  return <section>
    <h2 id={heading}>{t("projectDetail.requirement")}</h2>
    {(!draft || stale) && <>
      {stale && <p className="project-detail-muted">{t("projectHome.contractCurrent")}</p>}
      <p className="project-long-text">{project.goal || t("projectHome.noGoal")}</p>
      {!!project.criteria?.length && <>
        <p className="project-detail-muted">{t("projectHome.contractCriteria")}</p>
        <ul className="project-home-needs">{project.criteria.map((criterion, index) => <li key={index}>{criterion}</li>)}</ul>
      </>}
    </>}
    {!draft && canEdit && <button ref={editButton} type="button" className="project-text-action"
      aria-disabled={busy || (savedRevision !== null && revision < savedRevision)}
      onClick={() => {if (!busy && (savedRevision === null || revision >= savedRevision)) openEdit();}}>
      {t("projectHome.contractEdit")}
    </button>}
    {savedRevision !== null && <p role="status" className="project-detail-muted">{t("projectHome.contractSaved")}</p>}
    {draft && <form aria-labelledby={heading} aria-busy={saving} className="project-contract-form"
      onSubmit={submit} onKeyDown={submitShortcut}>
      {(stale || error) && <p role="alert" ref={errorMessage} tabIndex={-1} className="project-detail-error">
        {stale ? t("projectHome.contractConflict") : error}
      </p>}
      <fieldset className="project-contract-fields" disabled={saving || busy}>
        <label className="project-followup-field">
          {t("projectHome.goal")}
          <textarea ref={goalInput} name="project-goal" rows={4} value={draft.goal}
            onChange={event => setDraft({...draft, goal: event.target.value})}/>
        </label>
        <label className="project-followup-field">
          {t("projectHome.contractCriteria")}
          <textarea name="project-criteria" rows={3} value={draft.criteria}
            placeholder={t("projectHome.contractCriteriaPlaceholder")}
            onChange={event => setDraft({...draft, criteria: event.target.value})}/>
        </label>
        {!!draft.tasks.length && <p className="project-detail-muted">{t("projectHome.contractPending")}</p>}
        {draft.tasks.map(task => <fieldset key={task.id} className="project-contract-fields">
          <legend>{task.title}</legend>
          {task.member && <small className="project-detail-muted">{task.member}</small>}
          <label className="project-followup-field">
            {t("projectHome.contractInstructions")}
            <textarea name={`task-${task.id}-instructions`} rows={3} value={task.instructions}
              onChange={event => editTask(task.id, "instructions", event.target.value)}/>
          </label>
          <label className="project-followup-field">
            {t("projectHome.contractCriteria")}
            <textarea name={`task-${task.id}-criteria`} rows={2} value={task.criteria}
              placeholder={t("projectHome.contractCriteriaPlaceholder")}
              onChange={event => editTask(task.id, "criteria", event.target.value)}/>
          </label>
        </fieldset>)}
      </fieldset>
      <div className="project-authority-actions">
        <button type="submit" className="project-text-action" disabled={stale || saving || busy || !patch}>
          {saving && <span aria-hidden="true" className="mr-2 inline-block size-3 animate-spin rounded-full border border-current border-r-transparent motion-reduce:animate-none"/>}
          {t("projectHome.contractConfirm")}
        </button>
        <button type="button" className="project-text-action" disabled={saving} onClick={closeEdit}>{t("common.cancel")}</button>
      </div>
    </form>}
  </section>;
}
