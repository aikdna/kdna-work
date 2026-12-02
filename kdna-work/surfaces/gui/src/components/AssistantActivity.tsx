import {useTranslation} from "react-i18next";
import type {Item, TodoItem} from "../types";
import {toolPresentation} from "../toolPresentation";
import {Markdown} from "./Markdown";
import {TurnProgress} from "./TurnProgress";

type ToolItem=Extract<Item,{kind:"tool"}>;
export type AssistantPending="question"|"planreq"|"approval"|"dirreq"|undefined;

// A projection of actual current-turn events, not a model-authored progress estimate.
export function assistantActivity(items:Item[]) {
  let start=items.length-1;
  while(start>=0&&items[start].kind!=="user"&&items[start].kind!=="connector")start--;
  const turn=items.slice(start+1);
  const tools=turn.filter((item):item is ToolItem=>item.kind==="tool");
  return {
    current:[...tools].reverse().find(item=>item.status==="…"&&item.phase==="started"),
    proposed:[...tools].reverse().find(item=>item.status==="…"&&item.phase==="proposed"),
    recent:[...tools].reverse().find(item=>item.status!=="…"&&item.status!=="unconfirmed"),
    narration:[...turn].reverse().find((item):item is Extract<Item,{kind:"assistant"}>=>item.kind==="assistant")?.text,
  };
}

export function AssistantActivity({items,todo,running,pending,compacting,streaming,subagents,startedAt,onRespond}: {
  items:Item[];todo:TodoItem[];running:boolean;pending?:AssistantPending;compacting:boolean;
  streaming:boolean;subagents:number;startedAt?:number|null;onRespond:()=>void;
}) {
  const {t}=useTranslation();
  if(!running&&!pending)return null;
  const activity=assistantActivity(items);
  const currentTool=activity.current||activity.proposed;
  const current=currentTool&&toolPresentation(currentTool.name,currentTool.args,currentTool.status,currentTool.phase);
  const recent=activity.recent&&toolPresentation(activity.recent.name,activity.recent.args,activity.recent.status,activity.recent.phase);
  const plan=todo.find(item=>item.status==="in_progress");
  return <section className="assistant-activity" data-testid="assistant-activity" aria-label={t("assistantDesk.workProgress")}>
    <div className="assistant-activity-label">{t(pending?"assistantDesk.waitingForYou":"assistantDesk.currentAction")}</div>
    <div className="assistant-activity-current" role="status" aria-live="polite">
      {pending?<><span>{t(pending==="question"?"assistantDesk.answerNeeded":pending==="planreq"?"assistantDesk.planDecisionNeeded":"assistantDesk.permissionNeeded")}</span> <button className="assistant-text-button" onClick={onRespond}>{t("assistantDesk.openResponse")}</button></>
        :compacting?t("app.compacting")
        :current?<span>{current.stateLabel} · {current.text}</span>
        :streaming?t("assistantDesk.replying")
        :activity.narration?<Markdown text={activity.narration}/>
        :plan?<Markdown text={plan.content}/>
        :t("assistantDesk.preparingNext")}
    </div>
    {recent&&<div className="assistant-activity-recent" data-testid="assistant-activity-recent">
      <span>{recent.stateLabel} · </span>{recent.text}
    </div>}
    <TurnProgress todo={todo} running={running} subagents={subagents} startedAt={startedAt}/>
  </section>;
}
