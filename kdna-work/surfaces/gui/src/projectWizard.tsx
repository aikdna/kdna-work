// Project creation: configure two steps, review the start setting, then submit once.
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { DEFAULT_PROMOTION_CHOICE, promotionRuns, type PromotionChoice } from "./projectPromotion";
import { PageBack, PageShell, PageTitle } from "./components/PageShell";

/** 向导第 2 步的一行员工（甲 §9.3 第 2 步的三样）。 */
export interface WizardEmployee {
  name: string;
  /** `resident`＝常驻员工（在「员工」页建）／`project`＝项目员工（在这里建）。 */
  tenure: "resident" | "project";
  duty: string;
}

export interface WizardDraft {
  name: string;
  goal: string;
  workspace: string;
  employees: WizardEmployee[];
  /** 甲 §10.1：自定义角色**先给自由文本**（可存岗位库是后续；本批只给自由文本这一半）。 */
  customRole: string;
  runMode: PromotionChoice;
}

export function emptyWizardDraft(): WizardDraft {
  return { name: "", goal: "", workspace: "", employees: [{ name: "", tenure: "project", duty: "" }], customRole: "", runMode: DEFAULT_PROMOTION_CHOICE };
}

/** 第 1 步能不能往前走（甲 §9.3：名字＋目标（一句话）＋工作目录）。 */
export function wizardStepOneReady(draft: WizardDraft): boolean {
  return !!(draft.name.trim() && draft.goal.trim());
}

/** 第 2 步："可再添一个"；空行不算（不静默塞一个空员工）。 */
export function addWizardEmployee(draft: WizardDraft): WizardDraft {
  return { ...draft, employees: [...draft.employees, { name: "", tenure: "project", duty: "" }] };
}
export function filledWizardEmployees(draft: WizardDraft): WizardEmployee[] {
  return draft.employees.filter((e) => e.name.trim() || e.duty.trim());
}

/** 只有**显式选"创建并运行"**才合并（与批次 2 同一套语义；甲 §9.2）。 */
export function wizardRuns(draft: WizardDraft): boolean {
  return promotionRuns(draft.runMode);
}

const STEPS = ["project", "employees", "run"] as const;
export type WizardStep = (typeof STEPS)[number];
const WIZARD_INTRO_KEYS = {
  project: {title: "projects.wizardIntroProject", help: "projects.wizardHelpProject"},
  employees: {title: "projects.wizardIntroEmployees", help: "projects.wizardHelpEmployees"},
  run: {title: "projects.wizardIntroRun", help: "projects.wizardHelpRun"},
} as const satisfies Record<WizardStep, {title: string; help: string}>;

export function ProjectWizard({ open, busy, error, onCreate, onClose }: {
  open: boolean;
  busy?: boolean;
  error?: string;
  onCreate: (draft: WizardDraft) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<WizardDraft>(emptyWizardDraft);
  const [step, setStep] = useState<WizardStep>("project");
  const contentRef = useRef<HTMLDivElement>(null);
  const pageId = useId();
  const stepFrame = useRef<number | null>(null);
  const stepFrameEpoch = useRef(0);
  const cancelStepFrame = useCallback(() => {
    ++stepFrameEpoch.current;
    if (stepFrame.current !== null) cancelAnimationFrame(stepFrame.current);
    stepFrame.current = null;
  }, []);
  useEffect(() => {
    if (!open) return;
    const content = contentRef.current;
    (content?.querySelector<HTMLElement>('[data-testid="wizard-name"]:not(:disabled)')
      || content?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]'))?.focus();
    return cancelStepFrame;
  }, [open, cancelStepFrame]);
  if (!open) return null;
  const set = (patch: Partial<WizardDraft>) => setDraft((d) => ({ ...d, ...patch }));
  const setEmployee = (i: number, patch: Partial<WizardEmployee>) =>
    setDraft((d) => ({ ...d, employees: d.employees.map((e, j) => (j === i ? { ...e, ...patch } : e)) }));
  const stepTitle: Record<WizardStep, string> = {
    project: t("projects.wizardStepProject"),
    employees: t("projects.wizardStepEmployees"),
    run: t("projects.wizardStepRun"),
  };
  const ready = wizardStepOneReady(draft);
  const index = STEPS.indexOf(step);
  const go = (next: WizardStep, focusPanel = true) => {
    cancelStepFrame();
    const epoch = stepFrameEpoch.current;
    const origin = document.activeElement;
    setStep(next);
    stepFrame.current = requestAnimationFrame(() => {
      if (epoch !== stepFrameEpoch.current) return;
      stepFrame.current = null;
      const content = contentRef.current;
      const panel = content?.querySelector<HTMLElement>('[role="tabpanel"]');
      if (!content || panel?.getAttribute("aria-labelledby") !== `${pageId}-tab-${next}`) return;
      // A user may already have selected another field before this frame runs.
      // Keep that choice and its scroll position instead of redirecting input.
      const active = document.activeElement;
      const selectedTab = content.querySelector<HTMLElement>(`[data-testid="wizard-step-${next}"][aria-selected="true"]`);
      if (active !== origin && active !== document.body && active !== selectedTab) return;
      content.closest('.page-scroll')?.scrollTo?.({ top: 0 });
      if (focusPanel) {
        const target = next === "run" ? panel?.querySelector<HTMLElement>('h2')
          : panel?.querySelector<HTMLElement>('input:not(:disabled), textarea:not(:disabled)');
        (target || contentRef.current?.querySelector<HTMLElement>(`[data-testid="wizard-step-${next}"]`))?.focus({ preventScroll: true });
      }
    });
  };
  const submit = () => {
    if (busy || !ready) return;
    if (step !== "run") go(STEPS[index + 1]);
    else onCreate(draft);
  };
  const employees = filledWizardEmployees(draft);
  return (
    <PageShell className="project-wizard-page" width="wizard-page-content" testId="project-wizard">
      <PageTitle>{t("shell.newProject")}</PageTitle>
      <PageBack label={t("common.back")} testId="wizard-back" onClick={onClose} />
      <div ref={contentRef} className="wizard-form" aria-busy={!!busy}>
        <div className="wizard-steps" role="tablist" aria-label={t("shell.newProject")}>
          {STEPS.map((s, i) => (
            <button key={s} type="button" role="tab" aria-selected={step === s}
              id={`${pageId}-tab-${s}`} aria-controls={`${pageId}-panel`} tabIndex={step === s ? 0 : -1}
              className="wizard-step" data-testid={`wizard-step-${s}`}
              onKeyDown={event => {
                const current = STEPS.indexOf(step);
                const next = event.key === "ArrowRight" ? (current + 1) % STEPS.length
                  : event.key === "ArrowLeft" ? (current + STEPS.length - 1) % STEPS.length
                  : event.key === "Home" ? 0 : event.key === "End" ? STEPS.length - 1 : -1;
                if (next >= 0) { event.preventDefault(); go(STEPS[next], false); document.getElementById(`${pageId}-tab-${STEPS[next]}`)?.focus(); }
              }}
              onClick={() => go(s, false)}>
              <span className="wizard-step-number" aria-hidden="true">{i + 1}</span>
              <span>{stepTitle[s]}</span>
            </button>
          ))}
        </div>
        <form onSubmit={event => { event.preventDefault(); submit(); }}>
          <fieldset className="wizard-step-content" role="tabpanel" id={`${pageId}-panel`} aria-labelledby={`${pageId}-tab-${step}`} disabled={!!busy}>
            <div className="wizard-section-intro">
              <h2 tabIndex={-1}>{t(WIZARD_INTRO_KEYS[step].title)}</h2>
              <p>{t(WIZARD_INTRO_KEYS[step].help)}</p>
            </div>
            {step === "project" && <>
              <div className="wizard-field"><label htmlFor={`${pageId}-name`}>{t("projects.wizardName")}</label>
                <input id={`${pageId}-name`} name="project-name" autoComplete="off" data-testid="wizard-name" placeholder={t("projects.wizardNamePlaceholder")} value={draft.name} onChange={(e) => set({ name: e.target.value })} /></div>
              <div className="wizard-field"><label htmlFor={`${pageId}-goal`}>{t("projects.wizardGoal")}</label>
                <textarea id={`${pageId}-goal`} name="project-goal" data-testid="wizard-goal" rows={4} placeholder={t("projects.wizardGoalPlaceholder")} value={draft.goal} onChange={(e) => set({ goal: e.target.value })} /></div>
              <div className="wizard-field"><label htmlFor={`${pageId}-workspace`}>{t("projects.wizardWorkspace")}<span className="wizard-optional">{t("projects.wizardOptional")}</span></label>
                <input id={`${pageId}-workspace`} name="project-workspace" autoComplete="off" aria-describedby={`${pageId}-workspace-help`} data-testid="wizard-workspace" value={draft.workspace} onChange={(e) => set({ workspace: e.target.value })} />
                <p id={`${pageId}-workspace-help`} className="wizard-field-help">{t("projects.wizardWorkspaceHelp")}</p></div>
            </>}
            {step === "employees" && <>
              {draft.employees.map((e, i) => (
                <div className="wizard-employee-row" key={i} data-testid={`wizard-employee-${i}`}>
                  <div className="wizard-employee-heading"><span>{t("projects.wizardEmployeeNumber", { number: i + 1 })}</span><span data-testid={`wizard-employee-tenure-${i}`}>{t("projects.tenureProject")}</span></div>
                  <div className="wizard-field"><label htmlFor={`${pageId}-employee-name-${i}`}>{t("roster.createName")}</label>
                    <input id={`${pageId}-employee-name-${i}`} name={`employee-name-${i}`} autoComplete="off" data-testid={`wizard-employee-name-${i}`} placeholder={t("projects.wizardEmployeePlaceholder")} value={e.name}
                      onChange={(ev) => setEmployee(i, { name: ev.target.value })} /></div>
                  <div className="wizard-field"><label htmlFor={`${pageId}-employee-duty-${i}`}>{t("projects.wizardDuty")}</label>
                    <input id={`${pageId}-employee-duty-${i}`} name={`employee-duty-${i}`} data-testid={`wizard-employee-duty-${i}`} placeholder={t("projects.wizardDutyPlaceholder")} value={e.duty}
                      onChange={(ev) => setEmployee(i, { duty: ev.target.value })} /></div>
                </div>
              ))}
              <div className="wizard-local-actions">
                <button type="button" className="assistant-text-button" data-testid="wizard-add-employee"
                  onClick={() => setDraft(addWizardEmployee)}><span aria-hidden="true">＋</span>{t("projects.wizardAddEmployee")}</button>
                <p className="wizard-field-help" data-testid="wizard-resident-home">{t("projects.wizardResidentHome")}</p>
              </div>
              <div className="wizard-field"><label htmlFor={`${pageId}-custom-role`}>{t("projects.wizardCustomRole")}<span className="wizard-optional">{t("projects.wizardOptional")}</span></label>
                <textarea id={`${pageId}-custom-role`} name="project-shared-requirements" rows={2} data-testid="wizard-custom-role" placeholder={t("projects.wizardRequirementsPlaceholder")} value={draft.customRole} onChange={(e) => set({ customRole: e.target.value })} /></div>
            </>}
            {step === "run" && <>
              <div className="wizard-summary">
                <div className="wizard-summary-heading"><span>{t("projects.wizardSummary")}</span><button type="button" onClick={() => go("project")}>{t("projects.wizardEdit")}</button></div>
                <dl>
                  <div><dt>{t("projects.wizardName")}</dt><dd>{draft.name.trim() || t("projects.wizardNotFilled")}</dd></div>
                  <div><dt>{t("projects.wizardStepEmployees")}</dt><dd>{employees.length ? employees.map(e => `${e.name.trim() || t("projects.wizardNotFilled")}${e.duty.trim() ? ` — ${e.duty.trim()}` : ""}`).join("\n") : t("projects.wizardDefaultTeam")}</dd></div>
                  <div className="wizard-summary-wide"><dt>{t("projects.wizardGoal")}</dt><dd>{draft.goal.trim() || t("projects.wizardNotFilled")}</dd></div>
                  {draft.customRole.trim() && <div className="wizard-summary-wide"><dt>{t("projects.wizardCustomRole")}</dt><dd>{draft.customRole.trim()}</dd></div>}
                  {draft.workspace.trim() && <div className="wizard-summary-wide"><dt>{t("projects.wizardWorkspace")}</dt><dd>{draft.workspace.trim()}</dd></div>}
                </dl>
              </div>
              <div className="wizard-run-options" role="radiogroup" aria-label={t("projects.wizardStepRun")}>
                {(["create", "create-and-run"] as const).map(mode => <label className="wizard-run-option" key={mode}>
                  <input type="radio" name={`${pageId}-run-mode`} data-testid={`wizard-run-${mode}`} checked={draft.runMode === mode} onChange={() => set({ runMode: mode })} />
                  <span><strong>{t(mode === "create" ? "projects.wizardRunLater" : "projects.wizardRunNow")}</strong>
                    <span>{t(mode === "create" ? "projects.wizardRunLaterHelp" : "projects.wizardRunNowHelp")}</span></span>
                </label>)}
              </div>
              <p className="wizard-hint" data-testid="wizard-run-hint">{t("projects.wizardRunConfirmHelp")}</p>
            </>}
          </fieldset>
          {error && <p role="alert" className="wizard-error" data-testid="wizard-error">{error}</p>}
          {busy && <p className="wizard-hint wizard-busy-status" role="status">{t("projects.wizardCreating")}</p>}
          <div className="wizard-footer">
            {index > 0 && <button type="button" className="wizard-previous" data-testid="wizard-previous" onClick={() => go(STEPS[index - 1])}>{t("projects.wizardPrevious")}</button>}
            <button type="submit" className="wizard-primary" disabled={!!busy || !ready}
              aria-busy={!!busy} data-testid={step === "run" ? "wizard-create" : "wizard-next"}>
              {busy && <span className="sidebar-activity-spinner" aria-hidden="true" />}
              {t(step === "run" ? "projects.wizardCreate" : "projects.wizardNext")}
            </button>
          </div>
        </form>
      </div>
    </PageShell>
  );
}
