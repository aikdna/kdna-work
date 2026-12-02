import type { StudioDocument } from "./KdnaStudioTypes";

// Synthetic reading examples only. They are never added to the file catalog or activation store.
const zh: StudioDocument[] = [
  {
    id: "expression", title: "我的表达取舍", domain: "内容创作", relation: "mine",
    stage: "draft", version: "0.1", updated: "2026-10-04", author: "示例作者",
    summary: "先让读者看清正在发生什么，再提出值得相信的判断。简洁要保留会改变含义的条件。",
    source: "这是合成演示内容。场景设定为：一位作者从自己的100篇文章出发，通过关键访谈澄清当前愿意采用的表达取舍。没有读取你的文章，也不代表你的真实观点。",
    changes: ["从文章中的表达习惯，整理出三个值得继续讨论的问题。", "将开头的选择从固定套路改为依据读者是否理解问题。"],
    issues: [
      {
        id: "opening", question: "开头先给结论，还是先呈现处境？",
        judgment: "如果读者已经清楚问题，先给结论，让他尽快判断是否需要继续。\n如果读者还没有意识到问题，先呈现一个他能认出的处境，再把判断带出来。处境应真实、具体，不为了制造悬念拖延解释。",
        why: "开头的任务是建立共同的问题，而不是证明作者很会写。当读者已经在等答案时，铺垫会增加负担；当他尚未理解问题时，一句结论又容易成为与他无关的口号。",
        conditions: "紧急说明、操作指引和明确求解优先给答案。经验分享可以从处境进入，但不应隐瞒会改变结论的条件。",
        source: "演示访谈：比较两种文章开头后形成的候选判断。它不是对真实作者习惯的自动认定。",
      },
      {
        id: "precision", question: "为了简洁，可以删掉哪些内容？",
        judgment: "删掉重复解释、炫耀性的术语和不能推进理解的例子。保留会改变结论的条件、必要的事实依据，以及读者作出选择所需的差别。\n一句话是否值得留下，看它是否帮助读者理解或判断，而不只看它是否好听。",
        why: "长度减少不等于理解变容易。删掉关键条件，可能让文字更顺，却把一项有限判断变成了过度承诺。",
        conditions: "面向熟悉背景的读者可以简化说明。面对陌生问题时，必要的具体例子可能比一句概括更节省理解成本。",
        source: "演示材料：一组简化前后的段落对照，以及作者在访谈中提出的修改理由。",
      },
      {
        id: "stance", question: "有鲜明立场时，怎样给读者留下思考空间？",
        judgment: "清楚说出自己的主张，也说明相信它的理由。区分事实、解释和价值选择；对尚未确定的部分保留诚实的表达。\n允许读者沿着理由得出不同选择，不把不同意等同于没有理解。",
        why: "判断的力量来自可以被理解和讨论的依据。把立场伪装成唯一事实，会让读者只能接受或离开，无法真正参与思考。",
        conditions: "安全底线和明确任务要求可以直接表达。开放的审美与价值问题，应说明所选标准及适用对象。",
        source: "演示访谈：从一次观点分歧中澄清作者希望与读者建立的关系。",
      },
    ],
  },
  {
    id: "visual-research", title: "让图解帮助理解", domain: "设计与信息表达", relation: "research",
    stage: "saved", version: "1.1", updated: "2026-10-03", author: "Agent研究示例",
    summary: "围绕读者需要理解的关系选择图形，让对齐、距离和层次承载信息。",
    source: "合成的受托研究示例，用于演示没有本人材料时怎样形成领域判断。下列内容不是实际文献调查报告，也没有引用真实作者的原话。",
    changes: ["补充了比较与流程两种任务的适用区别。", "明确装饰不能承担关键含义。"],
    issues: [
      {
        id: "relationship", question: "什么时候值得把文字改成图？",
        judgment: "当读者需要比较、追踪变化或理解组成关系时，优先尝试图解。先写清需要看见的关系，再选择相应的形状和布局。\n只有一句事实或一个直接动作时，清楚的文字通常已经足够。",
        why: "图形的价值在于同时呈现关系。把每个名词装进方框，却没有明确关系，只会增加阅读步骤。",
        conditions: "比较对象应使用一致尺度。流程图适合说明步骤与分支，不把所有概念都强行排成线性流程。",
        source: "演示研究综合：比较、过程和组成关系三个说明性案例。",
      },
      {
        id: "hierarchy", question: "怎样让读者先看到重要的内容？",
        judgment: "用位置、对齐、大小与留白建立阅读顺序。先安排一个清楚的主要信息，再让证据与补充内容各就其位。\n同等重要的对象保持同等视觉分量，颜色只在确有区分需要时使用。",
        why: "视觉层次使读者能够判断从哪里开始，以及哪些内容应一起理解。每一处都在强调，反而没有重点。",
        conditions: "需要精确比较的数据保留数值与单位。颜色不能成为唯一的类别或状态线索。",
        source: "演示研究综合：同一信息在不同层次布局中的对照。",
      },
    ],
  },
  {
    id: "editorial-notes", title: "关于证据与叙述的编辑笔记", domain: "内容创作", relation: "collected",
    stage: "saved", version: "1.0", updated: "2026-10-02", author: "示例编辑者",
    summary: "让叙述有吸引力，也让读者分得清观察、解释与尚未证实的猜想。",
    source: "这是一份虚构的收藏样例，用于体验阅读与基于他人内容继续创作。作者、材料和版本均为演示，不代表任何真实机构的政策。",
    changes: ["形成首个可阅读的演示版本，包含证据强度与引述边界两个议题。"],
    issues: [
      {
        id: "evidence", question: "一句有吸引力的话，能说得多确定？",
        judgment: "措辞的确定程度应与证据相称。观察到同时发生，不直接写成因果；单个案例不自动扩展为普遍规律。\n可以明确提出解释，但让读者知道它是一种解释，以及还有哪些可能。",
        why: "流畅的故事容易掩盖证据中的缺口。把已知、推断与未知分开，读者才能判断结论究竟支持到哪里。",
        conditions: "说明性案例可以帮助理解，但需让读者知道它不是实际研究结果。证据发生变化时，相关表述也应重新检查。",
        source: "虚构编辑笔记中的演示条目。",
      },
      {
        id: "quotation", question: "引用别人的观点时，哪些上下文要保留？",
        judgment: "保留会改变观点含义的对象、条件和范围。区分原作者说了什么、编辑怎样解释，以及当前文章准备怎样使用。",
        why: "一句话离开原来的问题，可能听起来更有力，却已经表达了另一个意思。读者需要能够辨认内容归属。",
        conditions: "摘要可以缩短篇幅，但不能把限制性表达改成普遍结论。基于原文的新判断应说明自己的贡献。",
        source: "虚构编辑笔记中的演示条目。",
      },
    ],
  },
  {
    id: "team-feedback", title: "我怎样给出有用的反馈", domain: "协作与领导力", relation: "mine",
    stage: "saved", version: "1.0", updated: "2026-10-01", author: "示例作者",
    summary: "从具体发生的事情进入，解释影响，再一起确定可以尝试的改变。",
    source: "个人判断系统的合成演示。由虚构的协作情境和访谈答案组成，不包含任何真实成员或团队信息。",
    changes: ["把对人的概括改成对具体行为、影响与下一步的讨论。", "保留反馈接收者补充情境的空间。"],
    issues: [
      {
        id: "specific", question: "反馈怎样从评价变成能继续工作的讨论？",
        judgment: "先说明具体看到了什么，再解释它对任务或协作产生的影响。邀请对方补充自己没有看到的情境，然后讨论下一次可以怎样做。\n避免用一次表现定义一个人。",
        why: "笼统的评价容易引发自我辩护，也难以转成行动。具体事实与影响更容易被核对，给改进留下空间。",
        conditions: "紧急风险需要先处理。对事实存在分歧时，先核对发生了什么，再讨论责任与改进。",
        source: "演示访谈：一次延迟交付之后，两种反馈方式的情境比较。",
      },
      {
        id: "ownership", question: "怎样给建议，同时保留对方的主动性？",
        judgment: "说明任务必须满足的要求，同时给实现方式留下选择。可以提出建议并解释依据，也允许对方提出更适合其情境的方案。",
        why: "共同目标和具体方法是不同层次。把所有建议都变成命令，会使责任与判断逐渐集中到给建议的人身上。",
        conditions: "安全、时间和协作接口等明确边界应讲清楚。需要统一执行时，说明统一的原因与范围。",
        source: "演示访谈：区分必须满足的要求与可以自主决定的方法。",
      },
    ],
  },
];

const en: StudioDocument[] = [
  {
    id: "expression", title: "My choices in expression", domain: "Content creation", relation: "mine",
    stage: "draft", version: "0.1", updated: "2026-10-04", author: "Example author",
    summary: "Help the reader see what is happening before asking them to accept a judgment. Keep the conditions that change its meaning.",
    source: "Synthetic demo content. The scenario follows an author exploring 100 of their articles through focused interviews. None of your articles have been read, and these statements do not represent your views.",
    changes: ["Three questions emerged from the example author’s writing habits.", "The opening now depends on whether the reader understands the problem, rather than a fixed formula."],
    issues: [
      {
        id: "opening", question: "Begin with the conclusion, or with the situation?",
        judgment: "When the reader already understands the problem, begin with the conclusion so they can decide whether to continue.\nWhen they have not noticed the problem, start with a situation they can recognize, then introduce the judgment. Keep that situation concrete and truthful; do not delay the explanation just to create suspense.",
        why: "An opening establishes a shared problem. Background becomes a burden when the reader is waiting for an answer. A bare conclusion can feel irrelevant when the problem is still unclear.",
        conditions: "Urgent explanations, instructions and direct questions usually need the answer first. Experience-based writing can begin with a situation, while retaining conditions that affect the conclusion.",
        source: "Demo interview: a candidate judgment developed by comparing two article openings. It is not an inference about a real author.",
      },
      {
        id: "precision", question: "What can be removed to make writing concise?",
        judgment: "Remove repetition, showy terminology and examples that do not advance understanding. Keep the conditions that change the conclusion, essential factual support and distinctions the reader needs to choose.\nKeep a sentence because it helps the reader understand or judge, not simply because it sounds good.",
        why: "Fewer words do not always mean easier understanding. Removing a crucial condition can make a paragraph smoother while turning a limited judgment into an overpromise.",
        conditions: "Readers familiar with the background may need less explanation. For an unfamiliar problem, a concrete example may require less effort than a compressed abstraction.",
        source: "Demo materials: paired paragraphs and the example author’s explanation of their edits.",
      },
      {
        id: "stance", question: "How can a clear position leave room for the reader to think?",
        judgment: "State the position clearly and explain the reasons for it. Distinguish facts, interpretations and value choices; express uncertainty honestly.\nAllow readers to follow the reasoning and choose differently. Disagreement does not necessarily mean misunderstanding.",
        why: "A judgment gains strength from reasons that can be understood and discussed. Presenting a position as the only possible fact leaves little room for meaningful thought.",
        conditions: "Safety boundaries and explicit task requirements can be stated directly. Open questions of taste and value need a clear account of the chosen standards and whom they serve.",
        source: "Demo interview: a disagreement used to explore the author’s intended relationship with readers.",
      },
    ],
  },
  {
    id: "visual-research", title: "Diagrams that help people understand", domain: "Design and information", relation: "research",
    stage: "saved", version: "1.1", updated: "2026-10-03", author: "Agent research example",
    summary: "Choose a visual form around the relationship a reader needs to see. Let alignment, distance and hierarchy carry meaning.",
    source: "A synthetic commissioned-research example. It shows how domain judgment might be developed without personal materials. It is not a completed literature review and contains no quotations from real authors.",
    changes: ["Clarified the distinction between comparison and process tasks.", "Made explicit that decoration should not carry essential meaning."],
    issues: [
      {
        id: "relationship", question: "When is a diagram worth using?",
        judgment: "Try a diagram when readers need to compare, follow a change or understand how parts relate. Define the relationship first, then choose a shape and layout.\nA single fact or direct action is often already clear in words.",
        why: "A diagram makes relationships visible together. Putting every noun in a box adds reading steps if the relationships remain unclear.",
        conditions: "Use consistent scales for comparisons. A flow diagram suits steps and branches; not every set of concepts is a linear process.",
        source: "Demo synthesis: illustrative examples of comparison, process and composition.",
      },
      {
        id: "hierarchy", question: "How does the reader find what matters first?",
        judgment: "Build a reading order through position, alignment, scale and space. Establish one clear main message, then place evidence and supporting information around it.\nGive equally important objects equal visual weight. Use color when there is a real distinction to communicate.",
        why: "Hierarchy tells readers where to begin and which elements belong together. If everything is emphasized, nothing provides a starting point.",
        conditions: "Keep values and units when precision matters. Color must not be the only signal for a category or status.",
        source: "Demo synthesis: contrasting layouts of the same information.",
      },
    ],
  },
  {
    id: "editorial-notes", title: "Editorial notes on evidence and narrative", domain: "Content creation", relation: "collected",
    stage: "saved", version: "1.0", updated: "2026-10-02", author: "Example editor",
    summary: "Make a story engaging while keeping observation, interpretation and unverified possibilities distinguishable.",
    source: "A fictional collected work for exploring reading and creating from someone else’s content. Its author, materials and version are examples, not the policy of a real organization.",
    changes: ["The first readable demo version covers strength of evidence and the context of quotations."],
    issues: [
      {
        id: "evidence", question: "How certain can an engaging statement be?",
        judgment: "Match the certainty of the wording to the evidence. Events occurring together do not establish causation, and a single case does not establish a universal rule.\nOffer an interpretation clearly, while showing that it is an interpretation and what other possibilities remain.",
        why: "A smooth narrative can hide gaps in the evidence. Separating what is known, inferred and unknown lets readers judge how far a conclusion reaches.",
        conditions: "An illustrative example can aid understanding when it is identified as an example. Revisit the wording when its evidence changes.",
        source: "An illustrative entry in the fictional editorial notes.",
      },
      {
        id: "quotation", question: "What context matters when quoting another person?",
        judgment: "Keep the subject, conditions and scope that affect the meaning. Distinguish what the original author said, how an editor interprets it and how this work intends to use it.",
        why: "A sentence can sound stronger outside its original question while expressing something different. Readers need to recognize whose contribution they are considering.",
        conditions: "A summary may shorten the text, but must not turn a qualified claim into a universal one. Identify a new judgment built from a source as a new contribution.",
        source: "An illustrative entry in the fictional editorial notes.",
      },
    ],
  },
  {
    id: "team-feedback", title: "How I give useful feedback", domain: "Collaboration and leadership", relation: "mine",
    stage: "saved", version: "1.0", updated: "2026-10-01", author: "Example author",
    summary: "Start with what happened, explain its impact and work together on a change worth trying.",
    source: "A synthetic personal judgment example, formed from fictional situations and interview answers. It contains no information about real people or teams.",
    changes: ["Replaced general judgments about a person with specific behavior, impact and a next step.", "Kept space for the recipient to add missing context."],
    issues: [
      {
        id: "specific", question: "How does feedback become a discussion that moves work forward?",
        judgment: "Describe what you observed, then explain its effect on the task or collaboration. Invite the other person to add context you may have missed, and discuss what to try next.\nAvoid defining a person by one performance.",
        why: "General criticism is hard to turn into action and often invites defensiveness. Specific observations and impacts can be checked and leave room for improvement.",
        conditions: "Address urgent risks first. When the facts are disputed, establish what happened before discussing responsibility and improvement.",
        source: "Demo interview: comparing two ways of giving feedback after a delayed delivery.",
      },
      {
        id: "ownership", question: "How can advice preserve the other person’s initiative?",
        judgment: "Explain what the task must achieve while leaving choices about how to achieve it. Offer a suggestion and its reasons, while welcoming an approach that fits the other person’s context better.",
        why: "A shared goal and a specific method are different things. Turning every suggestion into an instruction concentrates judgment and responsibility in the person giving advice.",
        conditions: "Make boundaries such as safety, timing and collaboration requirements explicit. When consistency is required, explain its reason and scope.",
        source: "Demo interview: distinguishing necessary requirements from methods that can be chosen independently.",
      },
    ],
  },
];

export function getStudioExamples(language: string): StudioDocument[] {
  return (language.toLowerCase().startsWith("zh") ? zh : en).map(document => ({
    ...document,
    changes: [...document.changes],
    issues: document.issues.map(issue => ({ ...issue })),
  }));
}
