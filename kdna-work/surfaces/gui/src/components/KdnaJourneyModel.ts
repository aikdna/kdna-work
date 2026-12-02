import { getJourneyCopy, type JourneyOption, type JourneyTopic } from "../locales/kdnaJourney";
import type { StudioDocument, StudioIssue } from "./KdnaStudioTypes";

export type { JourneyTopic } from "../locales/kdnaJourney";

/** Answers are observations from this journey, not a personality or an adoption record. */
export type JourneyAnswers = {
  scope: string;
  customScope: string;
  first: string;
  ambiguity: string;
  directions: number | null;
  flexibleDirections: boolean;
  presentation: string;
  ownPresentation: string;
  disagreement: string;
  exception: string;
  ownException: string;
  principle: string;
  title: string;
  edits: Record<string, string>;
  removed: string[];
};

export function blankJourneyAnswers(): JourneyAnswers {
  return {scope:"",customScope:"",first:"",ambiguity:"",directions:null,flexibleDirections:false,presentation:"",ownPresentation:"",disagreement:"",exception:"",ownException:"",principle:"",title:"",edits:{},removed:[]};
}

function interpolate(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (match, key: string) => Object.prototype.hasOwnProperty.call(values, key) ? String(values[key]) : match);
}

/** Builds an editable interface gift. It neither writes a protocol file nor enables Work use. */
export function buildJourneyDocument(
  answers: JourneyAnswers,
  lang: string,
  options: { id: string; version: string; updated: string },
): StudioDocument {
  const copy = getJourneyCopy(lang);
  const model = copy.model;
  const issues: StudioIssue[] = [];
  const choose = (options: JourneyOption[], id: string) => options.find(option => option.id === id);
  const sourceChoice = (step: number, option: JourneyOption) => interpolate(model.sourceChoice, {step,label:option.label,detail:option.detail});
  const sourceWords = (step: number, words: string) => interpolate(model.sourceWords, {step,words});
  const scopeOption = choose(copy.scopes, answers.scope);
  const scope = scopeOption ? (answers.scope === "other" ? answers.customScope.trim() : scopeOption.label) : "";
  const scopeSource = scopeOption ? [sourceChoice(1, scopeOption),...(answers.scope === "other" && answers.customScope.trim() ? [sourceWords(1, answers.customScope)] : [])].join("\n") : "";
  const scopeCondition = scope ? interpolate(model.scopeCondition,{scope}) : model.unknownScope;

  const add = (id: JourneyTopic, judgment: string, source: string) => {
    issues.push({id,question:model.questions[id],judgment,why:"",conditions:[scopeCondition,model.conditions[id]].filter(Boolean).join(" "),source:[scopeSource,source].filter(Boolean).join("\n")});
  };
  const addChoice = (id: JourneyTopic, step: number, options: JourneyOption[], value: string) => {
    const option = choose(options,value);
    const rule = model.rules[`${id}.${value}`];
    if(option && rule) add(id,rule,sourceChoice(step,option));
  };

  addChoice("first",2,copy.firsts,answers.first);
  addChoice("ambiguity",3,copy.ambiguities,answers.ambiguity);
  if(!answers.flexibleDirections && answers.directions !== null && Number.isInteger(answers.directions) && answers.directions >= 1 && answers.directions <= 3) {
    add("directions",interpolate(model.rules.directions,{count:answers.directions}),interpolate(model.sourceCount,{count:answers.directions}));
  }
  if(answers.presentation === "other" && answers.ownPresentation.trim()) {
    const option = choose(copy.presentations,"other")!;
    add("presentation",answers.ownPresentation.trim(),[sourceChoice(5,option),sourceWords(5,answers.ownPresentation)].join("\n"));
  } else {
    addChoice("presentation",5,copy.presentations,answers.presentation);
  }
  addChoice("disagreement",6,copy.disagreements,answers.disagreement);
  if(answers.principle.trim()) add("principle",answers.principle.trim(),sourceWords(8,answers.principle));

  const removed = new Set(answers.removed);
  const retained = issues.filter(issue => !removed.has(issue.id));
  const exceptionOption = choose(copy.exceptions,answers.exception);
  const exception = exceptionOption ? (answers.exception === "other" ? answers.ownException.trim() : model.exceptions[answers.exception] || "") : "";
  const exceptionSource = exceptionOption ? [sourceChoice(7,exceptionOption),...(answers.exception === "other" && answers.ownException.trim() ? [sourceWords(7,answers.ownException)] : [])].join("\n") : "";
  const exceptionTarget = ["directions","ambiguity","first"].map(id=>retained.find(issue=>issue.id===id)).find(Boolean);
  if(exception && exceptionTarget) {
    exceptionTarget.conditions += ` ${exception}`;
    exceptionTarget.source += `\n${exceptionSource}`;
  }

  const finalIssues = retained.map(issue => {
    if(!Object.prototype.hasOwnProperty.call(answers.edits,issue.id)) return issue;
    const edited = answers.edits[issue.id];
    return {...issue,judgment:edited.trim(),source:`${issue.source}\n${interpolate(model.sourceEdit,{words:edited})}`};
  });
  const source = [
    model.source,
    scopeSource,
    ...(answers.flexibleDirections ? [model.sourceFlexible] : []),
    ...(exception && !exceptionTarget ? [model.sourceUnattachedException,exceptionSource] : []),
  ].filter(Boolean).join("\n");

  return {
    id:options.id,version:options.version,updated:options.updated,
    title:answers.title.trim() || copy.defaultTitle,
    summary:finalIssues.length ? model.summary : model.emptySummary,
    domain:scope || model.domain,domains:scope ? [scope] : [],
    author:model.author,source,relation:"mine",stage:"draft",example:false,
    issues:finalIssues,changes:finalIssues.length ? [model.change] : [],
  };
}
