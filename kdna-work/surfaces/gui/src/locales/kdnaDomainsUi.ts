export type DomainUi = {
  title: string; backHome: string; backDomains: string; backDomain: string;
  introduction: string; introductionBody: string;
  newDomain: string; editDomain: string; continueEditing: string; saveDomain: string;
  saved: string; saveFailed: string; removeFailed: string; windowNote: string;
  templateLabel: string; templateHint: string;
  templates: { name: string; focus: string }[];
  yourDomains: string; noFocus: string; domainFocus: string; focusEmpty: string;
  nameLabel: string; namePlaceholder: string; nameRequired: string; nameDuplicate: string;
  focusLabel: string; focusPlaceholder: string; focusHint: string; optional: string; optionalDetails: string;
  editorIntro: string; editIntro: string; newDraft: string; pendingEdit: string;
  resumeNew: string; keepForLater: string; discard: string;
  discardTitle: string; discardBody: string; keepEditing: string; discardConfirm: string;
  works: string; worksHint: string; noWorks: string; linkWorks: string;
  chooseWorks: string; chooseWorksHint: string; searchWorks: string; searchPlaceholder: string;
  noDocuments: string; noMatches: string; draft: string; savedWork: string; example: string;
  openWork: (title: string) => string; unavailableWorks: (count: number) => string;
  unlinkUnavailable: string; workCount: (count: number) => string;
  sources: string; sourceIntro: string; noSources: string; addSource: string;
  sourceName: string; sourceNamePlaceholder: string; sourceLocation: string;
  sourceLocationPlaceholder: string; sourceKind: string;
  sourceKinds: { folder: string; file: string; link: string };
  sourceNameRequired: string; sourceLocationRequired: string;
  removeSource: (name: string) => string; sourceNumber: (count: number) => string;
  sourceCount: (count: number) => string; locationOnly: string;
  createWork: string; createFromQuestion: string; insights: string; insightsHint: string;
  removeDomain: string; removeTitle: (name: string) => string;
  removeBody: string; removeDraftWarning: string; keepDomain: string; removed: string;
  missingTitle: string; missingBody: string;
  previous: string; next: string; page: (current: number, total: number) => string;
};

const zh: DomainUi = {
  title: "领域管理", backHome: "返回 KDNA 欢迎页", backDomains: "返回领域管理", backDomain: "返回领域详情",
  introduction: "在你关心的领域，建立自己的判断体系",
  introductionBody: "把不同领域的思考与判断分别积累，让助手结合相应领域的资料与 KDNA，理解你、分析对话。",
  newDomain: "新建领域", editDomain: "编辑领域", continueEditing: "继续编辑", saveDomain: "保存领域",
  saved: "领域已保存在当前窗口。", saveFailed: "未能保存领域，修改仍保留在这里，请重试。",
  removeFailed: "未能移除领域，原有内容仍保留，请重试。", windowNote: "领域及未保存的编辑仅保留在当前窗口。",
  templateLabel: "看看可以怎样填写", templateHint: "这些只是参考，名称和问题都可以按你的情况填写。",
  templates: [
    { name: "写作", focus: "写文章时，怎样让读者在开头就明白重点？" },
    { name: "管理", focus: "交代任务时，怎样减少事后的反复确认？" },
    { name: "日常沟通", focus: "意见不同时，怎样把自己的想法说明白？" },
  ],
  yourDomains: "你的领域", noFocus: "尚未写下具体问题", domainFocus: "想弄清或改善的问题",
  focusEmpty: "还没有写下具体问题。可以从最近遇到的一件事开始，说说你想改善什么。",
  nameLabel: "领域名称", namePlaceholder: "例如：写作、管理、日常沟通", nameRequired: "请为这个领域起一个名字。",
  nameDuplicate: "已有同名领域，请换一个名字。", focusLabel: "你想弄清或改善什么？",
  focusPlaceholder: "例如：写文章时，怎样让读者在开头就明白重点？", focusHint: "先写一个具体问题，之后可以继续调整。",
  optional: "可选", optionalDetails: "补充资料和已有 KDNA", editorIntro: "先给这件事起个名称，再写下想弄清的问题。资料和已有 KDNA 可以以后再加。", editIntro: "调整名称和关注的问题，需要时再补充资料或 KDNA。",
  newDraft: "未保存的新领域", pendingEdit: "有未保存的修改", resumeNew: "继续新建领域", keepForLater: "稍后继续",
  discard: "放弃未保存的修改", discardTitle: "放弃这些修改？", discardBody: "这次尚未保存的内容会被清除，已保存的领域不变。",
  keepEditing: "继续编辑", discardConfirm: "放弃修改",
  works: "相关 KDNA", worksHint: "一个领域可以关联多份 KDNA，同一份 KDNA 也可以用于多个领域。", noWorks: "从一次具体经历或一个问题开始，把你的做法和理由整理成第一份 KDNA。",
  linkWorks: "关联已有 KDNA", chooseWorks: "选择已有 KDNA", chooseWorksHint: "把与这个领域有关的 KDNA 放在这里，内容保持不变。",
  searchWorks: "查找已有作品", searchPlaceholder: "按名称、作者或简介查找", noDocuments: "当前还没有可关联的作品。可以先保存领域，再从这里创建 KDNA。",
  noMatches: "没有找到匹配的作品，试试其他关键词。", draft: "草稿", savedWork: "已保存", example: "示例",
  openWork: title => `打开《${title}》`, unavailableWorks: count => `${count} 份已关联作品暂未出现在当前列表中，关联仍保留。`,
  unlinkUnavailable: "解除这些关联", workCount: count => count === 0 ? "尚未关联作品" : `${count} 份作品`,
  sources: "资料来源", sourceIntro: "记下相关文件夹、文件或网页的位置。目前只记录位置，不读取资料内容。",
  noSources: "资料不是必填项，需要时再补充。", addSource: "添加资料位置", sourceName: "资料名称",
  sourceNamePlaceholder: "例如：写作笔记", sourceLocation: "位置", sourceLocationPlaceholder: "粘贴本地路径或链接",
  sourceKind: "类型", sourceKinds: { folder: "文件夹", file: "文件", link: "链接" },
  sourceNameRequired: "请填写资料名称。", sourceLocationRequired: "请填写资料的位置。",
  removeSource: name => name ? `移除资料位置：${name}` : "移除这条资料位置", sourceNumber: count => `资料 ${count}`,
  sourceCount: count => `${count} 处资料`, locationOnly: "仅登记位置，未读取内容",
  createWork: "创建 KDNA", createFromQuestion: "从这个问题创建 KDNA", insights: "查看相关洞察", insightsHint: "使用中的反馈，可能帮你发现值得补充或修改的做法。",
  removeDomain: "移除领域", removeTitle: name => `移除“${name}”？`,
  removeBody: "只移除这个领域及其整理记录。已关联的 KDNA 和资料原文件不会删除。",
  removeDraftWarning: "这个领域尚未保存的编辑也会一并清除。", keepDomain: "保留领域", removed: "领域已移除，作品和资料原文件不变。",
  missingTitle: "这个领域已不在当前列表中", missingBody: "返回领域管理，选择另一个领域继续。未保存的编辑不会因此写入其他领域。",
  previous: "上一页", next: "下一页", page: (current, total) => `第 ${current} / ${total} 页`,
};

const en: DomainUi = {
  title: "Manage domains", backHome: "Back to KDNA welcome", backDomains: "Back to domains", backDomain: "Back to domain",
  introduction: "Develop your judgment in the areas that matter to you",
  introductionBody: "Build up your thinking and judgment by domain, so your assistant has the relevant materials and KDNA to understand you and analyze your conversations.",
  newDomain: "New domain", editDomain: "Edit domain", continueEditing: "Continue editing", saveDomain: "Save domain",
  saved: "Domain saved in this window.", saveFailed: "The domain could not be saved. Your changes are still here; please try again.",
  removeFailed: "The domain could not be removed. Its content is unchanged; please try again.", windowNote: "Domains and unsaved edits are kept for this window only.",
  templateLabel: "See examples of what to write", templateHint: "Use these as a reference, and write a name and question that fit your situation.",
  templates: [
    { name: "Writing", focus: "When writing an article, how can I make the point clear in the opening?" },
    { name: "Management", focus: "When assigning a task, how can I reduce the need for repeated clarification?" },
    { name: "Everyday communication", focus: "When we disagree, how can I explain my point of view clearly?" },
  ],
  yourDomains: "Your domains", noFocus: "No specific question yet", domainFocus: "What you want to understand or improve",
  focusEmpty: "No specific question yet. Start with a recent situation and what you would like to improve.",
  nameLabel: "Domain name", namePlaceholder: "For example: writing, management or everyday communication", nameRequired: "Give this domain a name.",
  nameDuplicate: "A domain with this name already exists. Choose another name.", focusLabel: "What would you like to understand or improve?",
  focusPlaceholder: "For example: how can I make an article's point clear in the opening?", focusHint: "Start with one specific question. You can refine it later.",
  optional: "Optional", optionalDetails: "Add materials and existing KDNA", editorIntro: "Give this area a name, then write down a question to explore. Materials and existing KDNA can come later.", editIntro: "Refine the name and question. Add materials or KDNA when you need them.",
  newDraft: "An unsaved new domain", pendingEdit: "Unsaved changes", resumeNew: "Continue new domain", keepForLater: "Continue later",
  discard: "Discard unsaved changes", discardTitle: "Discard these changes?", discardBody: "Your unsaved changes will be cleared. The saved domain will stay unchanged.",
  keepEditing: "Keep editing", discardConfirm: "Discard changes",
  works: "Related KDNA", worksHint: "A domain can connect several KDNA works, and the same KDNA can be used in several domains.", noWorks: "Start with one experience or question. Organize your approach and reasoning into your first KDNA.",
  linkWorks: "Connect existing KDNA", chooseWorks: "Choose existing KDNA", chooseWorksHint: "Keep KDNA related to this domain here. Its content stays unchanged.",
  searchWorks: "Find existing works", searchPlaceholder: "Search titles, authors or summaries", noDocuments: "There are no works to connect yet. Save the domain, then create a KDNA from it.",
  noMatches: "No matching works. Try another search.", draft: "Draft", savedWork: "Saved", example: "Example",
  openWork: title => `Open “${title}”`, unavailableWorks: count => `${count} connected ${count === 1 ? "work is" : "works are"} not in the current list. The connections are preserved.`,
  unlinkUnavailable: "Remove these connections", workCount: count => count === 0 ? "No connected works" : `${count} ${count === 1 ? "work" : "works"}`,
  sources: "Source materials", sourceIntro: "Note a relevant folder, file or web location. Only the location is recorded; its content is not read.",
  noSources: "Materials are optional. Add them when you need them.", addSource: "Add a source location", sourceName: "Source name",
  sourceNamePlaceholder: "For example: writing notes", sourceLocation: "Location", sourceLocationPlaceholder: "Paste a local path or link",
  sourceKind: "Type", sourceKinds: { folder: "Folder", file: "File", link: "Link" },
  sourceNameRequired: "Enter a name for this source.", sourceLocationRequired: "Enter the source location.",
  removeSource: name => name ? `Remove source location: ${name}` : "Remove this source location", sourceNumber: count => `Source ${count}`,
  sourceCount: count => `${count} ${count === 1 ? "source" : "sources"}`, locationOnly: "Location only · content not read",
  createWork: "Create KDNA", createFromQuestion: "Create KDNA from this question", insights: "View related insights", insightsHint: "Feedback from use may point to approaches worth adding or revising.",
  removeDomain: "Remove domain", removeTitle: name => `Remove “${name}”?`,
  removeBody: "This removes the domain and its organizational records. Connected KDNA works and original source files will not be deleted.",
  removeDraftWarning: "Unsaved edits to this domain will also be cleared.", keepDomain: "Keep domain", removed: "Domain removed. Works and original source files are unchanged.",
  missingTitle: "This domain is no longer in the current list", missingBody: "Return to domains and choose another. Unsaved edits will not be applied to a different domain.",
  previous: "Previous", next: "Next", page: (current, total) => `Page ${current} of ${total}`,
};

export function getDomainUi(language: string): DomainUi {
  return language.toLowerCase().startsWith("zh") ? zh : en;
}
