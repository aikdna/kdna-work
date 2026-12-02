export type JourneyTopic = "first" | "ambiguity" | "directions" | "presentation" | "disagreement" | "principle";
export type JourneyOption = { id: string; label: string; detail: string };
export type JourneyStep = {
  eyebrow: string;
  title: string;
  description: string;
  illustration: "task-start" | "goal-path" | "material-distillation" | "judgment-selection" | "judgment-reading" | "judgment-co-create" | "careful-revision" | "judgment-library";
};
export type JourneyCopy = {
  steps: JourneyStep[];
  scopes: JourneyOption[];
  firsts: JourneyOption[];
  ambiguities: JourneyOption[];
  presentations: JourneyOption[];
  disagreements: JourneyOption[];
  exceptions: JourneyOption[];
  next: string; back: string; skip: string; later: string; resume: string;
  defaultTitle: string; customScopeLabel: string; customScopePlaceholder: string;
  directionsLabel: string; directionsHint: string; flexibleDirections: string;
  ownPresentationLabel: string; ownPresentationPlaceholder: string;
  ownExceptionLabel: string; ownExceptionPlaceholder: string;
  principleLabel: string; principlePlaceholder: string;
  giftLabel: string; giftOpen: string; giftEdit: string; giftNote: string;
  model: {
    author: string; domain: string; summary: string; emptySummary: string;
    source: string; scopeCondition: string; unknownScope: string;
    sourceChoice: string; sourceWords: string; sourceCount: string;
    sourceFlexible: string; sourceEdit: string; sourceUnattachedException: string;
    change: string;
    questions: Record<JourneyTopic, string>;
    conditions: Record<JourneyTopic, string>;
    rules: Record<string, string>;
    exceptions: Record<string, string>;
  };
};

const zh: JourneyCopy = {
  steps: [
    {eyebrow:"01 / 从一件事开始",title:"先从你经常做的一件事开始。",description:"有些要求，你可能向助手解释过很多次。接下来从几件熟悉的小事出发，把这些要求整理成你的第一份 KDNA。先选一类常做的事；不确定的可以留白，以后都能改。",illustration:"task-start"},
    {eyebrow:"02 / 什么才算有用",title:"拿到第一版，你最先希望看见什么？",description:"哪一项会让你觉得：这次开始得不错？这能写清楚，第一版怎样才算帮上了忙。",illustration:"goal-path"},
    {eyebrow:"03 / 还没完全想清楚时",title:"需求还不完整，怎样开始比较好？",description:"把开始方式说清楚，免得你想先讨论时就收到成稿，或想先看小样时一直被追问。",illustration:"material-distillation"},
    {eyebrow:"04 / 留一些探索空间",title:"方向还没定，先看几个方案？",description:"拖动看看：一个方向可以更快深入，几个不同方向可以帮助比较。你也可以暂时不固定。",illustration:"judgment-selection"},
    {eyebrow:"05 / 看看你的表达品味",title:"同样的内容，你更愿意交出哪一版？",description:"结论、理由与条件都在，只是展开顺序不同。选更合你意的表达，也可以写自己的做法。",illustration:"judgment-reading"},
    {eyebrow:"06 / 给不同意见留个位置",title:"有更好的做法，怎样告诉你？",description:"当助手提出不同意见，你更容易接受哪种说明方式？",illustration:"judgment-co-create"},
    {eyebrow:"07 / 给判断留出例外",title:"什么时候，你会希望换一种做法？",description:"同一种做法不必适用于所有时候。回看刚才的选择：什么时候需要换一种做法？写下例外，留下的要求才不会成为硬套的规则。",illustration:"careful-revision"},
    {eyebrow:"08 / 留一句自己的话",title:"还有一句要求，希望以后少解释几遍？",description:"可以来自一次真实修改，也可以是今后想坚持的做法。一句话就好，暂时没有也没关系。",illustration:"judgment-co-create"},
    {eyebrow:"09 / 给你的第一份礼物",title:"你的第一份工作判断，已经有了起点。",description:"我们把刚才的回答整理成了一份内容，送给你。可以随时打开看看、修改，让它随着你的工作与认识继续发展。",illustration:"judgment-library"},
  ],
  scopes: [
    {id:"writing",label:"写作与表达",detail:"文章、说明、演示，以及把想法讲清楚。"},
    {id:"research",label:"研究与比较",detail:"寻找依据，理解分歧，比较不同选择。"},
    {id:"design",label:"设计与方案",detail:"形成方向，推敲方案，打磨具体表达。"},
    {id:"planning",label:"日常推进",detail:"明确下一步，安排工作，持续落实。"},
    {id:"other",label:"自己写一个",detail:"从你实际关心的工作开始。"},
  ],
  firsts: [
    {id:"action",label:"清楚的下一步",detail:"先让我知道建议做什么，以及从哪里开始。"},
    {id:"evidence",label:"判断背后的依据",detail:"先呈现关键依据与分歧，再给出建议。"},
    {id:"discovery",label:"值得尝试的新方向",detail:"先让我看见新的可能，并说明值得尝试的理由。"},
  ],
  ambiguities: [
    {id:"sample",label:"先做一个小样",detail:"把假设说清楚，看到初步结果后再继续。"},
    {id:"questions",label:"先聊清关键问题",detail:"先问最影响结果的几个问题，再往下做。"},
    {id:"directions",label:"先给几个可选方向",detail:"用不同方向帮助我明确需求，再选一个深入。"},
  ],
  presentations: [
    {id:"conclusion",label:"结论先行",detail:"建议每周留出 15 分钟复盘，及时发现问题。先试两周，再看是否保留。"},
    {id:"context",label:"从情境进入",detail:"问题拖到月底，往往已经难以回想。不如每周用 15 分钟复盘，先试两周。"},
    {id:"comparison",label:"把选择放在一起看",detail:"月底复盘省次数，每周复盘反馈更及时。建议每周用 15 分钟，先试两周再决定。"},
    {id:"other",label:"我想换一种表达",detail:"用自己的话补充喜欢的展开方式。"},
  ],
  disagreements: [
    {id:"direct",label:"直接指出，再给替代建议",detail:"把差别和依据讲清楚，让我及时看见新的可能。"},
    {id:"example",label:"先用例子让我看见差别",detail:"比较一个具体例子，再说明为什么建议换一种做法。"},
  ],
  exceptions: [
    {id:"hurry",label:"时间紧时，先给推荐方案",detail:"保留关键理由，减少展开与比较。"},
    {id:"research",label:"关键代价不清时，先补调查",detail:"先查清会影响选择的信息，再继续推进。"},
    {id:"other",label:"我来补充一种情境",detail:"说说什么时候希望采取不同做法。"},
    {id:"unsure",label:"暂时想不到",detail:"这处先留白，以后遇到具体情况再补。"},
  ],
  next:"继续",back:"上一步",skip:"这步先留白",later:"稍后继续",resume:"继续探索",
  defaultTitle:"我的工作判断 · 起点",customScopeLabel:"你关心的工作",customScopePlaceholder:"例如：课程设计、团队协作、软件开发",
  directionsLabel:"先比较几个方向",directionsHint:"{{count}} 个方向",flexibleDirections:"这要看任务，暂不固定",
  ownPresentationLabel:"你喜欢的展开方式",ownPresentationPlaceholder:"例如：先举一个具体例子，再解释其中的道理。",
  ownExceptionLabel:"什么情况下，怎样调整",ownExceptionPlaceholder:"例如：只是快速试验时，先做最小的一步。",
  principleLabel:"留给未来工作的一句话",principlePlaceholder:"例如：面向新手解释概念时，先举例，再给定义。",
  giftLabel:"根据你的回答整理",giftOpen:"打开看看",giftEdit:"让它更像我",giftNote:"这是可以继续修改的起点。当前界面预览尚未生成 .kdna 文件，也未在 Work 任务中采用。",
  model: {
    author:"你 · 引导回答",domain:"未分类",summary:"根据本次明确回答整理的工作判断起点，可在之后的实践中修改与发展。",emptySummary:"这份起点还没有具体判断。可以从一句自己的要求开始，慢慢补充。",
    source:"根据首次引导中的实际回答整理的礼物草稿；整理文字不代表本人逐条确认，也不表示已用于 Work。",
    scopeCondition:"适用于「{{scope}}」相关工作。",unknownScope:"具体工作范围尚未选择，应用前需要结合实际任务判断。",
    sourceChoice:"引导第 {{step}} 步 · 原选择「{{label}}」：{{detail}}",sourceWords:"引导第 {{step}} 步 · 个人原话「{{words}}」。",sourceCount:"引导第 4 步 · 明确选择先比较 {{count}} 个方向。",
    sourceFlexible:"引导第 4 步 · 原选择「这要看任务，暂不固定」；未生成固定数量要求。",sourceEdit:"后续直接修改的判断「{{words}}」；上方保留本次引导的原回答。",sourceUnattachedException:"引导第 7 步的补充尚未对应到一条开始或探索判断，暂作为原回答保留。",
    change:"从本次引导回答整理了第一份礼物草稿",
    questions:{first:"第一版先呈现什么？",ambiguity:"需求还不完整时，怎样开始？",directions:"方向未定时，先探索多少种可能？",presentation:"怎样展开表达更合适？",disagreement:"发现更合适的做法时，怎样提出？",principle:"我希望保留的一条工作要求"},
    conditions:{first:"形成第一版时。",ambiguity:"需求尚未完整明确时。",directions:"方向尚未确定时。",presentation:"呈现这类工作的说明、建议或成果时。",disagreement:"Agent 发现另一种做法可能更合适时。",principle:""},
    rules:{
      "first.action":"在第一版中，先说明建议做什么，以及可以从哪一步开始。",
      "first.evidence":"在第一版中，先呈现关键依据与分歧，再给出建议。",
      "first.discovery":"在第一版中，先呈现值得尝试的新方向，并说明值得尝试的理由。",
      "ambiguity.sample":"需求尚不完整时，先做一个小样并说明假设，再根据反馈继续。",
      "ambiguity.questions":"需求尚不完整时，先问最影响结果的几个问题，再继续推进。",
      "ambiguity.directions":"需求尚不完整时，先给不同的可选方向，帮助明确需求后再深入。",
      directions:"方向尚未确定时，先给 {{count}} 个有实质差异的方向，说明区别后再深入。",
      "presentation.conclusion":"呈现工作建议时，先说推荐什么，再分点解释理由和条件。",
      "presentation.context":"呈现工作建议时，先让人理解具体情境，再展开判断与建议。",
      "presentation.comparison":"呈现工作建议时，先并列比较不同选择，再说明推荐与取舍。",
      "disagreement.direct":"发现更合适的做法时，直接指出差别与依据，再给出替代建议。",
      "disagreement.example":"发现更合适的做法时，先用具体例子说明差别，再提出建议。",
    },
    exceptions:{hurry:"时间紧时，先给推荐方案与关键理由，减少展开与比较。",research:"关键代价尚不清楚时，先补充调查，再继续推进。"},
  },
};

const en: JourneyCopy = {
  steps: [
    {eyebrow:"01 / A familiar starting point",title:"Start with something you often do.",description:"You may have explained the same requirements to an assistant many times. A few familiar situations will help put them into your first KDNA. Choose something you often do. Leave anything uncertain blank; you can change it later.",illustration:"task-start"},
    {eyebrow:"02 / What makes it useful",title:"What would you like to see first in an initial draft?",description:"What would make you feel this is a useful start? Your answer helps explain what you need from a first version.",illustration:"goal-path"},
    {eyebrow:"03 / Before everything is clear",title:"When the brief is incomplete, how should we begin?",description:"Explain how you prefer to begin, so you get a discussion when you need one, or a small draft when that would help more.",illustration:"material-distillation"},
    {eyebrow:"04 / Room to explore",title:"Before choosing a direction, how many should we explore?",description:"Move the slider to see the difference. One direction offers focus; several offer comparison. You can also leave this open.",illustration:"judgment-selection"},
    {eyebrow:"05 / Your taste in expression",title:"Same content. Which version would you rather share?",description:"Each keeps the conclusion, reasons and conditions, with a different sequence. Choose one or describe your own approach.",illustration:"judgment-reading"},
    {eyebrow:"06 / Room for another view",title:"How should a better approach be brought to your attention?",description:"When the assistant disagrees, what kind of explanation helps you consider its suggestion?",illustration:"judgment-co-create"},
    {eyebrow:"07 / Leave room for exceptions",title:"When would you want a different approach?",description:"One approach may not suit every situation. Look back at your choices: when should the approach change? Exceptions keep a useful requirement from becoming an inflexible rule.",illustration:"careful-revision"},
    {eyebrow:"08 / A sentence of your own",title:"What would you like to explain less often?",description:"It can come from an actual revision or a practice you want to keep in the future. One sentence is enough; you can leave it open.",illustration:"judgment-co-create"},
    {eyebrow:"09 / A first gift for you",title:"Your first working judgments have a starting point.",description:"We have shaped your answers into a small work for you. Open it whenever you like, make changes, and let it develop with your work and understanding.",illustration:"judgment-library"},
  ],
  scopes:[
    {id:"writing",label:"Writing and expression",detail:"Articles, explanations, presentations and making ideas clear."},
    {id:"research",label:"Research and comparison",detail:"Find evidence, understand differences and compare choices."},
    {id:"design",label:"Design and proposals",detail:"Develop directions, refine approaches and shape their expression."},
    {id:"planning",label:"Everyday progress",detail:"Clarify the next step, organize work and follow through."},
    {id:"other",label:"An area of my own",detail:"Begin with the work that matters to you."},
  ],
  firsts:[
    {id:"action",label:"A clear next step",detail:"Show what you recommend doing and where to begin."},
    {id:"evidence",label:"The reasons behind the judgment",detail:"Present key evidence and differences before making a recommendation."},
    {id:"discovery",label:"A direction worth trying",detail:"Show a new possibility and explain why it is worth exploring."},
  ],
  ambiguities:[
    {id:"sample",label:"Make a small first draft",detail:"State the assumptions, then develop it using feedback."},
    {id:"questions",label:"Clarify the key questions first",detail:"Ask the few questions that most affect the result before proceeding."},
    {id:"directions",label:"Offer possible directions",detail:"Use different approaches to clarify the brief before developing one."},
  ],
  presentations:[
    {id:"conclusion",label:"Lead with the conclusion",detail:"Reserve 15 minutes each week to catch issues early. Try it for two weeks before deciding whether to keep it."},
    {id:"context",label:"Begin with the situation",detail:"By month-end, problems can be hard to recall. A 15-minute weekly reflection could help. Try it for two weeks."},
    {id:"comparison",label:"Compare the choices together",detail:"Monthly reflection takes fewer meetings; weekly reflection gives faster feedback. Try 15 minutes weekly for two weeks."},
    {id:"other",label:"I have another approach",detail:"Describe how you would like the content to unfold."},
  ],
  disagreements:[
    {id:"direct",label:"Point it out, then offer an alternative",detail:"Explain the difference and the evidence so I can see the new possibility."},
    {id:"example",label:"Show the difference through an example",detail:"Compare a concrete example, then explain the proposed change."},
  ],
  exceptions:[
    {id:"hurry",label:"Under time pressure, recommend one approach",detail:"Keep the key reasons and reduce the comparison."},
    {id:"research",label:"If key costs are unclear, investigate first",detail:"Clarify the information that would affect the choice before proceeding."},
    {id:"other",label:"I have another situation in mind",detail:"Describe when you would want a different approach."},
    {id:"unsure",label:"Nothing comes to mind yet",detail:"Leave this open and add a concrete situation later."},
  ],
  next:"Continue",back:"Back",skip:"Leave this open",later:"Continue later",resume:"Continue exploring",
  defaultTitle:"My working judgments · A starting point",customScopeLabel:"The work you have in mind",customScopePlaceholder:"For example: course design, team collaboration or software development",
  directionsLabel:"Directions to compare first",directionsHint:"{{count}} directions",flexibleDirections:"It depends on the task; leave this open",
  ownPresentationLabel:"Your preferred way to explain",ownPresentationPlaceholder:"For example: start with a concrete example, then explain the idea.",
  ownExceptionLabel:"When to take a different approach",ownExceptionPlaceholder:"For example: for a quick experiment, start with the smallest useful step.",
  principleLabel:"A sentence for future work",principlePlaceholder:"For example: when explaining a concept to newcomers, give an example before the definition.",
  giftLabel:"Shaped from your answers",giftOpen:"Open it",giftEdit:"Make it more like me",giftNote:"A starting point you can keep editing. This interface preview has not generated a .kdna file or adopted it in a Work task.",
  model:{
    author:"You · guided answers",domain:"Unclassified",summary:"A starting point shaped from your explicit answers, ready to develop through later work and reflection.",emptySummary:"There are no specific judgments here yet. Begin with one requirement of your own and add to it over time.",
    source:"A gift draft organized from actual answers in the first-use journey. The wording is not a claim of individual confirmation or adoption in Work.",
    scopeCondition:"For work involving {{scope}}.",unknownScope:"A specific work scope has not been chosen; consider the actual task before use.",
    sourceChoice:"Journey step {{step}} · Original choice: “{{label}}”. {{detail}}",sourceWords:"Journey step {{step}} · Your original words: “{{words}}”.",sourceCount:"Journey step 4 · Explicitly chose to compare {{count}} directions first.",
    sourceFlexible:"Journey step 4 · Original choice: “It depends on the task; leave this open”. No fixed count was generated.",sourceEdit:"Later direct revision: “{{words}}”. The original journey answer is preserved above.",sourceUnattachedException:"The addition from step 7 has no starting or exploration judgment to attach to yet and is retained as an original answer.",
    change:"Organized a first gift draft from this journey’s answers",
    questions:{first:"What should an initial draft present first?",ambiguity:"How should work begin with an incomplete brief?",directions:"How many possibilities should be explored before choosing?",presentation:"How should the content unfold?",disagreement:"How should a better approach be suggested?",principle:"A requirement I want to keep for my work"},
    conditions:{first:"When preparing an initial draft.",ambiguity:"When the brief is not yet fully clear.",directions:"When the direction has not yet been chosen.",presentation:"When presenting explanations, recommendations or results for this work.",disagreement:"When an agent identifies a potentially better approach.",principle:""},
    rules:{
      "first.action":"In an initial draft, first explain the recommended action and where to begin.",
      "first.evidence":"In an initial draft, present the key evidence and differences before making a recommendation.",
      "first.discovery":"In an initial draft, present a new direction worth exploring and explain why it is worth trying.",
      "ambiguity.sample":"When the brief is incomplete, make a small draft with explicit assumptions, then continue using feedback.",
      "ambiguity.questions":"When the brief is incomplete, ask the few questions that most affect the result before proceeding.",
      "ambiguity.directions":"When the brief is incomplete, offer different possible approaches to clarify it before developing one.",
      directions:"When the direction is undecided, offer {{count}} meaningfully different directions and explain their differences before proceeding.",
      "presentation.conclusion":"When presenting work recommendations, lead with the recommendation, then explain the reasons and conditions.",
      "presentation.context":"When presenting work recommendations, make the situation clear before developing the judgment and advice.",
      "presentation.comparison":"When presenting work recommendations, compare the choices together before explaining the recommendation and tradeoffs.",
      "disagreement.direct":"When a better approach is identified, point out the difference and evidence directly, then offer an alternative.",
      "disagreement.example":"When a better approach is identified, show the difference through a concrete example before making the suggestion.",
    },
    exceptions:{hurry:"Under time pressure, give the recommended approach and key reasons, reducing the comparison.",research:"When important costs are unclear, investigate them before proceeding."},
  },
};

export function getJourneyCopy(lang: string = "zh"): JourneyCopy {
  return lang.toLowerCase().startsWith("zh") ? zh : en;
}
