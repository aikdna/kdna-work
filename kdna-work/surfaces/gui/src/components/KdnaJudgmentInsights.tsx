import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { listFeedbackProposals, type FeedbackProposal } from "../api/kdnaFeedback";
import type { SoulStatus } from "../api/soulMemoryNotes";
import { FeedbackToJudgmentSheet } from "./FeedbackToJudgmentSheet";
import type { CreationStudioSeed } from "./KdnaWorkspace";
import { PageTitle } from "./PageShell";
import { SoulKdnaScreen } from "./SoulKdnaScreen";

export function KdnaJudgmentInsights({active,onSoulStatusChanged,onOpenInStudio}:{
  active:boolean;
  onSoulStatusChanged?:(status:SoulStatus)=>void;
  onOpenInStudio:(seed:CreationStudioSeed)=>void;
}) {
  const {t}=useTranslation();
  const [section,setSection]=useState<"soul"|"files">("soul");
  const [result,setResult]=useState<FeedbackProposal[]|"error"|null>(null);
  const [selected,setSelected]=useState<FeedbackProposal|null>(null);
  const [refresh,setRefresh]=useState(0);

  useEffect(()=>{
    if (!active||section!=="files") return;
    let current=true;
    setResult(null);
    void listFeedbackProposals({status:"draft_proposal"}).then(response=>{
      if(current)setResult(response.ok ? (response.proposals??[]).filter(proposal=>proposal.status==="draft_proposal") : "error");
    }).catch(()=>{if(current)setResult("error");});
    return ()=>{current=false;};
  },[active,section,refresh]);
  const refreshFiles=()=>setRefresh(value=>value+1);

  return <section className="kdna-judgment-insights" data-testid="kdna-judgment-insights">
    {active && <PageTitle>{t("kdnaSpace.pillarInsights")}</PageTitle>}
    <nav className="project-home-nav" aria-label={t("kdnaSpace.pillarInsights")}>
      <button type="button" aria-current={section==="soul"?"page":undefined} onClick={()=>setSection("soul")}>
        {t("soulScreen.title")}
      </button>
      <button type="button" aria-current={section==="files"?"page":undefined} onClick={()=>setSection("files")}>
        {t("kdnaSpace.insightsFiles")}
      </button>
    </nav>
    {section==="soul" ? <>
      <p className="kdna-insights-guide">{t("kdnaSpace.insightsSoulGuide")}</p>
      <SoulKdnaScreen active={active} reviewOnly onStatusChanged={onSoulStatusChanged}/>
    </> : <section aria-label={t("kdnaSpace.insightsFiles")}>
      <p className="kdna-insights-guide">{t("kdnaSpace.insightsFileGuide")}</p>
      {result===null ? <p role="status">{t("common.loading")}</p> : result==="error" ? <p role="alert">
        {t("kdnaStudio.feedback.loadFailed")} <button type="button" className="assistant-text-button" onClick={refreshFiles}>{t("common.retry")}</button>
      </p> : result.length ? <ul className="kdna-insight-proposals">
        {result.map(proposal=><li key={proposal.proposal_id}>
          <button type="button" className="project-task-entry" onClick={()=>setSelected(proposal)}>
            <span><strong>{proposal.draft.question||proposal.draft.title}</strong>
              <small>{proposal.mode==="revise_existing" ? proposal.target.asset_title : t("kdnaSpace.insightsNewFile")}</small></span>
            <span>{t("kdnaSpace.insightsReview")}</span>
          </button>
        </li>)}
      </ul> : <p>{t("kdnaSpace.insightsFileEmpty")}</p>}
    </section>}
    {active&&selected && <FeedbackToJudgmentSheet open key={selected.proposal_id} initialProposal={selected}
      taskId={selected.provenance.task_id} turnId={selected.provenance.turn_id} feedbackText={selected.provenance.feedback_text}
      onClose={()=>{setSelected(null);refreshFiles();}} onConfirmed={refreshFiles} onOpenInStudio={onOpenInStudio}/>}
  </section>;
}
