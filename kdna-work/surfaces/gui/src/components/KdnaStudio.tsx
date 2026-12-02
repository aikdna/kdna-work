import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { KdnaCandidate, LibraryAssetEntry, RealSaveResult } from "../api";
import { Composer, type ComposerDraft } from "./Composer";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import { PageAction, PageActions } from "./PageShell";
import { KdnaRealSavePanel } from "./KdnaRealSavePanel";
import type { StudioChoice, StudioDocument, StudioIssue, StudioSession } from "./KdnaStudioTypes";

const CHOICES: StudioChoice[] = ["conclusion", "situation", "context", "uncertain", "other"];
const REPLIES: Record<StudioChoice,string> = {conclusion:"replyConclusion",situation:"replySituation",context:"replyContext",uncertain:"replyUncertain",other:"replyOther"};
const JUDGMENTS: Record<StudioChoice,string> = {conclusion:"revisedConclusion",situation:"revisedSituation",context:"revisedContext",uncertain:"revisedUncertain",other:"revisedOther"};

export function KdnaStudio({active, session, versions, onChange, onExample, onSave, onRevise, onSavePersonal, onReadReal, onRetryMaterial}: {
  active: boolean; session: StudioSession; versions: StudioDocument[];
  onChange: (session: StudioSession)=>void; onExample:()=>void;
  onSave:(doc: StudioDocument)=>Promise<RealSaveResult>;
  onRevise:(doc: StudioDocument, note: string)=>Promise<RealSaveResult>;
  onSavePersonal:(doc: StudioDocument)=>void;
  onReadReal:(entry: LibraryAssetEntry)=>void;
  onRetryMaterial?: (title: string) => void;
}) {
  const {t} = useTranslation();
  const [pane,setPane] = useState<"conversation"|"document">("conversation");
  const [panel,setPanel] = useState<"document"|"materials"|"save">("document");
  const [saveResetKey,setSaveResetKey] = useState(0);
  const [issueId,setIssueId] = useState(session.document.issues[0]?.id || "");
  const [focusId,setFocusId] = useState("");
  const [editing,setEditing] = useState<StudioIssue|null>(null);
  const [editNotice,setEditNotice] = useState(false);
  const [materialInput,setMaterialInput] = useState("");
  const [status,setStatus] = useState("");
  const draft = useRef<ComposerDraft>({text:"",attachments:[]});
  const [editingChoice,setEditingChoice] = useState(false);
  const documentHeading = useRef<HTMLHeadingElement|null>(null);
  const topics = useRef<HTMLDetailsElement|null>(null);
  const editor = useRef<HTMLFormElement|null>(null);
  const scroll = useRef<HTMLDivElement|null>(null);
  const reply = useRef<HTMLDivElement|null>(null);
  const issue = session.document.issues.find(item=>item.id===issueId) || session.document.issues[0];
  const focused = session.document.issues.find(item=>item.id===focusId);
  const isInterview = session.id === "example-personal";
  const material = session.materialReview;
  const hasPastedSource = session.document.issues.some(item => !!item.material_source_digest);
  const changed = !!session.confirmedChoice || !!session.skipped;
  const clarified = changed && !session.skipped && !!session.confirmedChoice && session.confirmedChoice !== "uncertain" && session.confirmedChoice !== "other";

  useEffect(()=>{
    if(active && changed && reply.current && scroll.current) scroll.current.scrollTo({top:reply.current.offsetTop - scroll.current.offsetTop - 24,behavior:"auto"});
  },[active,changed,session.confirmedChoice]);

  const blockPendingEdit = () => {
    if(!editing) return false;
    setEditNotice(true); setPanel("document"); setPane("document");
    requestAnimationFrame(()=>editor.current?.querySelector<HTMLTextAreaElement>("textarea")?.focus());
    return true;
  };
  const cancelEdit = () => {setEditing(null);setEditNotice(false);};
  const choose = (value:StudioChoice) => onChange({...session,choice:value});
  const confirm = (choice:StudioChoice, skipped=false) => {
    if(blockPendingEdit()) return;
    const pending = skipped || choice === "uncertain" || choice === "other";
    const issues = session.document.issues.map(item=>item.id === "opening" ? {...item,judgment:t(`kdnaStudio.${JUDGMENTS[choice]}`),conditions:t(pending ? "kdnaStudio.initialConditions" : "kdnaStudio.revisedConditions"),source:t(pending ? "kdnaStudio.pendingSource" : "kdnaStudio.choiceSource")} : item);
    const choiceChanges = [t("kdnaStudio.choiceChange"),t("kdnaStudio.pendingChange")];
    onChange({...session,choice:skipped ? undefined : choice,confirmedChoice:skipped ? undefined : choice,skipped,document:{...session.document,issues,changes:[t(pending ? "kdnaStudio.pendingChange" : "kdnaStudio.choiceChange"),...session.document.changes.filter(change=>!choiceChanges.includes(change))]}});
    setEditingChoice(false); setEditing(null); setIssueId("opening"); setPanel("document"); setStatus(t(pending ? "kdnaStudio.pending" : "kdnaStudio.clarified"));
  };
  const startEdit = (value?:StudioIssue) => {
    if(blockPendingEdit()) return;
    setEditNotice(false);
    setEditing(value ? {...value} : {id:`issue-${Date.now()}`,question:"",judgment:"",why:"",conditions:"",source:t("kdnaStudio.manualSource")});
    setPanel("document"); setPane("document");
  };
  const editMaterialCandidate = (candidate: KdnaCandidate, index: number) => {
    if (!material?.digest || !candidate.source_refs.includes(material.title) || session.document.realSave || session.document.personalSave) return;
    startEdit({
      id: `material-judgment-${index + 1}`,
      question: t(`kdnaStudio.materialQuestions.${candidate.kind}`),
      judgment: candidate.statement,
      why: "",
      conditions: [candidate.applies_when, candidate.not_when && t("kdnaStudio.materialNotWhen", { exception:candidate.not_when })].filter(Boolean).join("\n"),
      source: material.title,
      form: candidate.kind === "axiom" || candidate.kind === "boundary" ? "rule" : "conclusion",
      material_source_digest: material.digest,
    });
    requestAnimationFrame(() => editor.current?.querySelector<HTMLTextAreaElement>("textarea")?.focus());
  };
  const keepEdit = () => {
    if(!editing?.question.trim() || !editing.judgment.trim()) return;
    const previous = session.document.issues.find(item=>item.id===editing.id);
    const next = {...editing,question:editing.question.trim(),judgment:editing.judgment.trim()};
    if(previous && (["question","judgment","why","conditions"] as const).every(field=>previous[field]===next[field])) {cancelEdit();return;}
    if(previous) {
      const contribution = t("kdnaStudio.manualContribution");
      next.source = previous.source.endsWith(contribution) ? previous.source : t("kdnaStudio.manualRevisionSource",{source:previous.source || t("kdnaStudio.manualSource"),contribution});
    }
    const revisesInterview = isInterview && next.id === "opening";
    onChange({...session,...(revisesInterview ? {choice:undefined,confirmedChoice:undefined,skipped:false} : {}),document:{...session.document,issues:previous ? session.document.issues.map(item=>item.id===next.id ? next : item) : [...session.document.issues,next],changes:[t("kdnaStudio.manualChange"),...session.document.changes.filter(change=>change!==t("kdnaStudio.manualChange") && (!revisesInterview || (change!==t("kdnaStudio.choiceChange") && change!==t("kdnaStudio.pendingChange"))))]}});
    setIssueId(next.id); cancelEdit(); setStatus(t("kdnaStudio.edited"));
  };
  const openPanel = (value:"materials"|"save") => {
    if(blockPendingEdit()) return;
    setPanel(value); setPane("document");
  };
  const closePanel = () => {
    const previous=panel; setPanel("document");
    if(previous === "save") setSaveResetKey(key=>key+1);
    requestAnimationFrame(()=> document.querySelector<HTMLButtonElement>(`[data-testid="${previous === "materials" ? "kdna-materials-open" : "kdna-save-open"}"]`)?.focus({preventScroll:true}));
  };
  const discuss = () => {if(issue){setFocusId(issue.id);setPane("conversation"); requestAnimationFrame(()=>scroll.current?.parentElement?.querySelector<HTMLTextAreaElement>("textarea")?.focus({preventScroll:true}));}};

  return <section className="kdna-studio" data-testid="kdna-studio" data-pane={pane}>
    {active && <PageActions><span className="kdna-studio-top-status" data-testid="kdna-studio-status"><span className="kdna-studio-dot"/>{t(session.document.personalSave ? "kdnaStudio.personalSavedState" : session.document.realSave ? "kdnaStudio.realSavedState" : session.example ? "kdnaStudio.example" : material ? "kdnaStudio.draft" : "kdnaStudio.preview")}</span>
      <PageAction className="kdna-studio-action" onClick={()=>openPanel("materials")} label={t("kdnaStudio.materials")} data-testid="kdna-materials-open"><Icon name="folder" size={15}/><span>{t("kdnaStudio.materials")}</span></PageAction>
      <PageAction className="kdna-studio-action kdna-studio-save-action" onClick={()=>openPanel("save")} label={t("kdnaStudio.save")} data-testid="kdna-save-open"><Icon name="book" size={15}/><span>{t("kdnaStudio.save")}</span></PageAction>
    </PageActions>}
    <div className="kdna-studio-mobile-switch" role="group" aria-label={t("kdnaStudio.creationTitle")}>
      <button type="button" aria-pressed={pane==="conversation"} onClick={()=>setPane("conversation")}>{t("kdnaStudio.conversation")}</button>
      <button type="button" aria-pressed={pane==="document"} onClick={()=>setPane("document")} data-testid="kdna-mobile-document">{t("kdnaStudio.document")}<span>{session.document.issues.length}</span></button>
    </div>
    <div className="kdna-studio-columns">
      <div className="kdna-studio-dialogue">
        <div className="kdna-studio-dialogue-scroll hairline-scroll" ref={scroll}>
          {isInterview ? <details className="kdna-studio-start-context"><summary>{t("kdnaStudio.startContext")}</summary><div className="kdna-studio-intent"><p>{session.intent}</p></div><p className="kdna-studio-progress">{t("kdnaStudio.sampleProgress")}</p></details> : material ? (
            <details className="kdna-studio-start-context" data-testid="kdna-pasted-material"><summary>{material.title}</summary><div className="kdna-studio-intent"><p>{session.intent}</p></div></details>
          ) : <div className="kdna-studio-intent"><p>{session.intent}</p></div>}
          {isInterview ? <>
            <div className="kdna-studio-agent-copy"><p>{t("kdnaStudio.sampleOpening")}</p></div>
            <div className="kdna-studio-source-pair"><blockquote><small>{t("kdnaStudio.earlyLabel")}</small><p>{t("kdnaStudio.earlyQuote")}</p></blockquote><blockquote><small>{t("kdnaStudio.recentLabel")}</small><p>{t("kdnaStudio.recentQuote")}</p></blockquote></div>
            {!changed || editingChoice ? <fieldset className="kdna-studio-interview" data-testid="kdna-interview"><legend>{t("kdnaStudio.interviewQuestion")}</legend><p>{t("kdnaStudio.interviewHint")}</p>
              <div className="kdna-studio-choices">{CHOICES.map(choice=><label key={choice} className={session.choice===choice?"is-selected":""}>
                <input type="radio" name={`choice-${session.id}`} value={choice} checked={session.choice===choice} onChange={()=>choose(choice)} data-testid={`kdna-choice-${choice}`}/>
                <span><strong>{t(`kdnaStudio.choices.${choice}`)}</strong>{session.choice===choice && <small>{t(`kdnaStudio.choiceHints.${choice}`)}</small>}</span>
              </label>)}</div>
              <button type="button" className="kdna-studio-primary" disabled={!session.choice} onClick={()=>session.choice&&confirm(session.choice)} data-testid="kdna-confirm-choice">{t("kdnaStudio.confirmChoice")}<Icon name="chevronRight" size={15}/></button>
              <details className="kdna-studio-skip"><summary>{t("kdnaStudio.skipInterview")}</summary><p>{t("kdnaStudio.skipHint")}</p><button type="button" className="kdna-studio-text-button" onClick={()=>confirm("uncertain",true)}>{t("kdnaStudio.skipInterview")}<Icon name="chevronRight" size={13}/></button></details>
            </fieldset> : <div className="kdna-studio-reply" ref={reply}>
              <div className="kdna-studio-user-choice"><Icon name="chat" size={14}/><span>{t(session.skipped ? "kdnaStudio.skipInterview" : `kdnaStudio.choices.${session.confirmedChoice || "uncertain"}`)}</span><button type="button" onClick={()=>setEditingChoice(true)} aria-label={t("kdnaStudio.updateChoice")}><Icon name="pencil" size={14}/></button></div>
              <p>{t(session.skipped ? "kdnaStudio.replySkipped" : `kdnaStudio.${REPLIES[session.confirmedChoice || "uncertain"]}`)}</p>
              <button type="button" className="kdna-studio-changed" onClick={()=>{setPane("document");setPanel("document");documentHeading.current?.focus({preventScroll:true});}}><span><Icon name="pencil" size={15}/>{t("kdnaStudio.changed")}</span><strong>{session.document.issues.find(item=>item.id==="opening")?.question}</strong><Icon name="chevronRight" size={16}/></button>
            </div>}
          </> : material ? (
            <section className="kdna-studio-pending" data-testid="kdna-material-review">
              <h2>{t("kdnaStudio.materialCandidates")}</h2>
              {material.status === "loading" && <p role="status">{t("kdnaStudio.materialExtracting")}</p>}
              {material.status === "error" && (
                <>
                  <p role="alert" data-testid="kdna-material-error">{t(material.error === "no_llm_configured" || material.error === "llm_call_failed"
                    ? "kdnaStudio.materialModelUnavailable" : material.error === "material_too_long" ? "kdnaStudio.materialTooLong" : "kdnaStudio.materialExtractFailed")}</p>
                  {material.error !== "material_too_long" && <button type="button" className="kdna-studio-secondary" onClick={() => onRetryMaterial?.(material.title)}>{t("kdnaStudio.materialRetry")}</button>}
                </>
              )}
              {material.status === "ready" && <>
                <p>{t("kdnaStudio.materialReviewHint")}</p>
                <ul className="space-y-t2">
                  {material.candidates.map((candidate, index) => {
                    const adopted = session.document.issues.find(item => item.id === `material-judgment-${index + 1}`);
                    const rejected = material.rejected.includes(index);
                    const sourced = candidate.source_refs.includes(material.title);
                    const canReview = !adopted && !rejected && !session.document.realSave && !session.document.personalSave;
                    return (
                      <li key={index} className="rounded-tok border border-line p-t3 [overflow-wrap:anywhere]" data-testid={`kdna-material-candidate-${index}`}>
                        <h3 className="mb-t2 text-body text-ink">{adopted?.judgment || candidate.statement}</h3>
                        {!adopted && candidate.applies_when && <p>{candidate.applies_when}</p>}
                        {!adopted && candidate.not_when && <p>{t("kdnaStudio.materialNotWhen", { exception:candidate.not_when })}</p>}
                        {!sourced && <p>{t("kdnaStudio.materialUnverified")}</p>}
                        {adopted && <p>{t("kdnaStudio.materialAdopted")}</p>}
                        {rejected && <p>{t("kdnaStudio.materialRejected")}</p>}
                        {canReview && <div className="flex flex-wrap gap-t2">
                          {sourced && <button type="button" className="kdna-studio-secondary" onClick={() => editMaterialCandidate(candidate, index)}>{t("kdnaStudio.materialEditAdopt")}</button>}
                          <button type="button" className="kdna-studio-text-button" onClick={() => {
                            if (!blockPendingEdit()) onChange({...session, materialReview:{...material, rejected:[...material.rejected, index]}});
                          }}>{t("kdnaStudio.materialReject")}</button>
                        </div>}
                      </li>
                    );
                  })}
                </ul>
              </>}
            </section>
          ) : <div className="kdna-studio-pending" data-testid="kdna-pending-research"><Icon name="pencil" size={20}/><h2>{t("kdnaStudio.intentRecorded")}</h2><p>{t("kdnaStudio.pendingResearch")}</p><button type="button" className="kdna-studio-text-button" onClick={()=>{if(!blockPendingEdit()) onExample();}}>{t("kdnaStudio.sample")}<Icon name="chevronRight" size={14}/></button></div>}
          {session.notes.map((note,index)=><div className="kdna-studio-recorded-note" key={index}><p>{note}</p><small>{t("kdnaStudio.noteRecorded")}</small></div>)}
        </div>
        <div className="kdna-studio-composer-dock">
          {focused && <div className="kdna-studio-focus"><Icon name="quote" size={13}/><span>{focused.question}</span><button type="button" aria-label={t("kdnaStudio.clearFocus")} onClick={()=>setFocusId("")}><Icon name="x" size={13}/></button></div>}
          {active && <Composer minimal mode="discuss" modeReady configurationDisabled connected running={false} model=""
            retainedDraft={draft} draftIdentity={`kdna-${session.id}`} dictationOwner={`kdna-${session.id}`} placeholder={t("kdnaStudio.inputHint")}
            onSend={(text,attachments=[])=>{onChange({...session,notes:[...session.notes,focused ? `${focused.question}\n${text}` : text],materials:[...session.materials,...attachments.map(item=>item.name)]});return true;}}
            onInterrupt={()=>{}} onModeChange={()=>{}} onModelChange={()=>{}}/>}
          <p className="kdna-studio-composer-note">{t("kdnaStudio.conversationNote")}</p>
        </div>
      </div>

      <aside className="kdna-studio-candidate hairline-scroll" aria-label={t("kdnaStudio.document")} data-testid="kdna-candidate">
        <div hidden={panel !== "save"}>
          <KdnaRealSavePanel session={session} versions={versions} onSave={onSave} onRevise={onRevise} onSavePersonal={hasPastedSource ? undefined : onSavePersonal} onReadReal={onReadReal} onClose={closePanel} resetKey={saveResetKey}/>
        </div>
        {panel === "materials" ? <section className="kdna-studio-side-panel" data-testid="kdna-materials">
          <div className="kdna-studio-panel-heading"><h2>{t("kdnaStudio.materialTitle")}</h2><button type="button" onClick={closePanel} aria-label={t("kdnaStudio.close")}><Icon name="x" size={17}/></button></div>
          <p>{t("kdnaStudio.materialHint")}</p>
          {isInterview && <><p className="kdna-studio-example-note">{t("kdnaStudio.materialExample")}</p><div className="kdna-studio-material-row"><Icon name="folder" size={22}/><span><strong>{t("kdnaStudio.sourceArticles")}</strong><small>{t("kdnaStudio.sourceArticlesHint")}</small></span></div><div className="kdna-studio-material-row"><Icon name="file" size={22}/><span><strong>{t("kdnaStudio.sourceNotes")}</strong><small>{t("kdnaStudio.sourceNotesHint")}</small></span></div></>}
          {material && <div className="kdna-studio-material-row"><Icon name="file" size={19}/><span>{material.title}</span></div>}
          {!isInterview && !material && !session.materials.length && <p className="kdna-studio-material-empty">{t("kdnaStudio.noMaterials")}</p>}
          {session.materials.map((material,index)=><div className="kdna-studio-material-row" key={index}><Icon name="file" size={19}/><span>{material}</span><button type="button" aria-label={`${t("kdnaStudio.remove")} ${material}`} onClick={()=>onChange({...session,materials:session.materials.filter((_,i)=>i!==index)})}><Icon name="x" size={14}/></button></div>)}
          <form onSubmit={event=>{event.preventDefault();if(materialInput.trim()){onChange({...session,materials:[...session.materials,materialInput.trim()]});setMaterialInput("");}}} className="kdna-studio-material-form"><label htmlFor={`material-${session.id}`}>{t("kdnaStudio.addMaterial")}</label><textarea id={`material-${session.id}`} value={materialInput} onChange={event=>setMaterialInput(event.target.value)} placeholder={t("kdnaStudio.materialPlaceholder")}/><button type="submit" className="kdna-studio-secondary" disabled={!materialInput.trim()}><Icon name="plus" size={15}/>{t("kdnaStudio.add")}</button></form>
        </section> : panel === "save" ? null : <>
          <div className="kdna-studio-document-heading"><span><Icon name="book" size={15}/>{t("kdnaStudio.document")}</span><span>{t("kdnaStudio.draft")}</span></div>
          <h2 className="kdna-studio-document-title" ref={documentHeading} tabIndex={-1}>{session.document.title}</h2>
          <p className="kdna-studio-document-summary">{session.document.summary}</p>
          {session.document.issues.length > 0 && <details ref={topics} className="kdna-studio-topic-picker"><summary><span>{issue?.question}</span><small>{t("kdnaStudio.allTopics",{count:session.document.issues.length})}<Icon name="chevronDown" size={13}/></small></summary><nav className="kdna-studio-topic-list" aria-label={t("kdnaStudio.topics")}>
            {session.document.issues.map((item,index)=><button type="button" key={item.id} aria-current={issue?.id===item.id ? "true" : undefined} onClick={()=>{if(!blockPendingEdit()){setIssueId(item.id);if(topics.current){topics.current.open=false;topics.current.querySelector("summary")?.focus();}}}}><span>{String(index+1).padStart(2,"0")}</span><span>{item.question}</span>{item.id==="opening"&&isInterview&&<i className={clarified?"is-resolved":""} aria-label={t(clarified?"kdnaStudio.clarified":"kdnaStudio.pending")}/>}</button>)}
          </nav></details>}
          {editing ? <form className="kdna-studio-editor" ref={editor} onSubmit={event=>{event.preventDefault();keepEdit();}} data-testid="kdna-issue-editor">
            {editNotice && <p className="kdna-studio-form-error" role="alert" data-testid="kdna-pending-edit">{t("kdnaStudio.pendingEdit")}</p>}
            {([['question','editQuestion'],['judgment','editJudgment']] as const).map(([field,key])=><label key={field}><span>{t(`kdnaStudio.${key}`)}</span><textarea aria-label={t(`kdnaStudio.${key}`)} value={editing[field]} onChange={event=>setEditing({...editing,[field]:event.target.value})} rows={field==='judgment'?5:2} required/></label>)}
            <details className="kdna-studio-edit-support"><summary>{t("kdnaStudio.editSupport")}{(editing.why.trim() || editing.conditions.trim()) && <span> · {t("kdnaStudio.hasContent")}</span>}</summary>
              {([['why','editWhy'],['conditions','editConditions']] as const).map(([field,key])=><label key={field}><span>{t(`kdnaStudio.${key}`)}</span><textarea aria-label={t(`kdnaStudio.${key}`)} value={editing[field]} onChange={event=>setEditing({...editing,[field]:event.target.value})} rows={3}/></label>)}
            </details>
            <div className="kdna-studio-editor-actions"><button type="submit" className="kdna-studio-primary" disabled={!editing.question.trim()||!editing.judgment.trim()}>{t(editing.material_source_digest && !session.document.issues.some(item => item.id === editing.id) ? "kdnaStudio.materialAdopt" : "kdnaStudio.applyEdit")}</button><button type="button" className="kdna-studio-text-button" onClick={cancelEdit}>{t("kdnaStudio.cancel")}</button></div>
          </form> : issue ? <article className="kdna-studio-issue" data-testid="kdna-current-issue">
            <div className="kdna-studio-issue-heading"><span>{t("kdnaStudio.editJudgment")}</span><button type="button" onClick={()=>startEdit(issue)} data-testid="kdna-edit-issue"><Icon name="pencil" size={13}/>{t("kdnaStudio.edit")}</button></div>
            <p className="kdna-studio-judgment">{issue.judgment}</p>
            {(issue.why.trim() || issue.conditions.trim()) && <details open className="kdna-studio-reasoning"><summary>{t("kdnaStudio.details")}</summary>{issue.why.trim() && <><h3>{t("kdnaStudio.why")}</h3><p>{issue.why}</p></>}{issue.conditions.trim() && <><h3>{t("kdnaStudio.when")}</h3><p>{issue.conditions}</p></>}</details>}
            <details className="kdna-studio-source-details"><summary>{t("kdnaStudio.source")}</summary><p className="kdna-studio-source-note">{issue.source}</p></details>
            <button type="button" className="kdna-studio-secondary" onClick={discuss}><Icon name="chat" size={14}/>{t("kdnaStudio.discuss")}</button>
          </article> : <div className="kdna-studio-empty-document"><LineIllustration name="material-distillation"/><h3>{t("kdnaStudio.emptyTitle")}</h3><p>{t("kdnaStudio.emptyHint")}</p><button type="button" className="kdna-studio-secondary" onClick={()=>startEdit()}><Icon name="pencil" size={15}/>{t("kdnaStudio.newIssue")}</button></div>}
          {!editing&&session.document.issues.length>0&&<button type="button" className="kdna-studio-add-issue" onClick={()=>startEdit()}><Icon name="plus" size={14}/>{t("kdnaStudio.addIssue")}</button>}
          {status&&<p className="kdna-studio-inline-status" role="status">{status}</p>}
        </>}
      </aside>
    </div>
  </section>;
}
