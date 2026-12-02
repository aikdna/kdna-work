// 批次 2（纯前端"零后台改法"）：**立项＝一条会话的升格**（定稿 §四／§9.2；规格 §1.4／§1.7／§1.8）。
//
// · 入口：聊天框「＋」里的"把这次对话立成项目"（`components/Composer.tsx` 的 `attachMenu` 一项）。
// · 弹窗＝**立项 agent 跟用户确认的那个卡**：摆出 **名字／目标／人／角色／判据**，两个动作
//   **只创建（默认）／创建并运行**——**默认两段式**：不显式选"创建并运行"就**停在未运行**。
// · **"新任务"按钮上不得出现该选项**（那条路只负责开一条会话；此处不改 `Sidebar` 的新任务行）。
// · **零后台改动**：走既有 `POST /v1/projects/plan` → `plans/{id}/confirm` → `plans/{id}/apply`；
//   两态由既有事实推导（`projectBoard.ts: projectStateOf`），**不加任何状态字段**。
//
// 放在 `src/`（不是 `components/`）：本批的验收要求
// `git diff --name-only --diff-filter=A <base>..HEAD -- …/components` **为空**（不新增组件文件）；
// 它本身不是消息渲染件（规格 §1.15：消息一律复用 `Transcript`／`TurnGroup`）。
import { useId, useRef } from "react";
import { createPortal } from "react-dom";
import { usePanelDialog } from "./usePanelDialog";
import { useTranslation } from "react-i18next";
import type { ProjectPlanDraft } from "./api";

/** 弹窗上的两个动作。**默认＝`create`**（"只创建"，两段式的第一段）。 */
export type PromotionChoice = "create" | "create-and-run";
export const DEFAULT_PROMOTION_CHOICE: PromotionChoice = "create";

/** 选择 → 建完是否立刻跑（**只有显式选"创建并运行"才合并**，定稿 §9.2）。 */
export function promotionRuns(choice: PromotionChoice): boolean {
  return choice === "create-and-run";
}

export interface PromotionView {
  name: string;
  goal: string;
  owner: string;
  roles: string[];
  criteria: string[];
}

/** 计划草稿 → 弹窗要摆出的五样（**全部来自草稿既有字段**，不新增接口）。 */
export function promotionViewOf(plan: ProjectPlanDraft | undefined): PromotionView {
  if (!plan) return { name: "", goal: "", owner: "", roles: [], criteria: [] };
  const roles = (plan.roles || []).map((r) => r?.title || "").filter(Boolean);
  const stageRoles = (plan.stages || []).map((s) => s?.role || "").filter(Boolean);
  const criteria = (plan.acceptance || []).length
    ? (plan.acceptance || [])
    : (plan.stages || []).flatMap((s) => s?.criteria || []);
  return {
    name: plan.title || plan.requirement || "",
    goal: plan.goal || plan.requirement || "",
    owner: plan.owner || "",
    roles: Array.from(new Set(roles.length ? roles : stageRoles)),
    criteria: Array.from(new Set(criteria)),
  };
}

/**
 * 立项弹窗（纯呈现）：**名字／目标／人／角色／判据** ＋ 两个动作。
 * 选择由上层持有（`choice`），默认是 `DEFAULT_PROMOTION_CHOICE`＝只创建。
 */
export function PromotionDialog({ open, view, choice, busy, error, onChoice, onConfirm, onClose }: {
  open: boolean;
  view: PromotionView;
  choice: PromotionChoice;
  busy?: boolean;
  error?: string;
  onChoice: (c: PromotionChoice) => void;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDivElement>(null);
  const dialogId = useId();
  usePanelDialog(dialogRef, open, "project-promotion", () => { if (!busy) onClose(); });
  if (!open) return null;
  const row = (label: string, value: string, testid: string) =>
    value ? <div className="promote-row"><span className="promote-label">{label}</span><span data-testid={testid}>{value}</span></div> : null;
  return createPortal(
    <div ref={dialogRef} tabIndex={-1} className="promote-backdrop" role="dialog" aria-modal="true"
      aria-labelledby={`${dialogId}-title`} aria-busy={!!busy} data-testid="promote-dialog">
      <section className="promote-card">
        <h3 id={`${dialogId}-title`}>{t("projects.promoteTitle")}</h3>
        {row(t("projects.promoteName"), view.name, "promote-name")}
        {row(t("projects.promoteGoal"), view.goal, "promote-goal")}
        {row(t("projects.promotePeople"), view.owner, "promote-people")}
        {row(t("projects.promoteRoles"), view.roles.join(" · "), "promote-roles")}
        {row(t("projects.promoteCriteria"), view.criteria.join(" · "), "promote-criteria")}
        <div className="promote-actions" role="group" aria-label={t("projects.promoteTitle")}>
          <button type="button" className="btn" data-testid="promote-choice-create"
            aria-pressed={choice === "create"} onClick={() => onChoice("create")}>
            {t("projects.promoteCreateOnly")}
          </button>
          <button type="button" className="btn" data-testid="promote-choice-create-and-run"
            aria-pressed={choice === "create-and-run"} onClick={() => onChoice("create-and-run")}>
            {t("projects.promoteCreateAndRun")}
          </button>
        </div>
        <p className="promote-hint" data-testid="promote-hint">
          {choice === "create-and-run" ? t("projects.promoteCreateAndRunHint") : t("projects.promoteCreateOnlyHint")}
        </p>
        {error && <p role="alert" className="promote-error" data-testid="promote-error">{error}</p>}
        <div className="promote-actions">
          <button type="button" className="btn" disabled={!!busy} data-testid="promote-confirm" onClick={onConfirm}>
            {/* 确认键**复用所选动作自己的字面**（不另造第三个动作的文案）⇒ 本批零新增文案。 */}
            {choice === "create-and-run" ? t("projects.promoteCreateAndRun") : t("projects.promoteCreateOnly")}
          </button>
          <button type="button" className="assistant-text-button" disabled={!!busy} onClick={onClose}>{t("common.cancel")}</button>
        </div>
      </section>
    </div>, document.body
  );
}
