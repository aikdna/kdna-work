import { describe, expect, it } from "vitest";
import { getJourneyCopy } from "../locales/kdnaJourney";
import { blankJourneyAnswers, buildJourneyDocument, type JourneyAnswers } from "./KdnaJourneyModel";

const coordinate = {id:"guided-gift-test",version:"1.0",updated:"This window"};
const build = (patch: Partial<JourneyAnswers> = {}, lang = "zh") => buildJourneyDocument({...blankJourneyAnswers(),...patch},lang,coordinate);

describe("guided judgment gift", () => {
  it("starts without selected answers and does not share mutable defaults", () => {
    const first = blankJourneyAnswers();
    const second = blankJourneyAnswers();
    expect(first.directions).toBeNull();
    expect(first.flexibleDirections).toBe(false);
    expect(first.title).toBe("");
    for(const key of ["scope","customScope","first","ambiguity","presentation","ownPresentation","disagreement","exception","ownException","principle"] as const) expect(first[key]).toBe("");
    first.edits.first = "A local edit";
    first.removed.push("principle");
    expect(second.edits).toEqual({});
    expect(second.removed).toEqual([]);
  });

  it("can reveal an empty gift without inventing defaults or claiming activation", () => {
    const document = build();
    expect(document.issues).toEqual([]);
    expect(document.changes).toEqual([]);
    expect(document.domains).toEqual([]);
    expect(document.title).toBe("我的工作判断 · 起点");
    expect(document.stage).toBe("draft");
    expect(document.example).toBe(false);
    expect(document).toMatchObject(coordinate);
    expect(document).not.toHaveProperty("path");
    expect(document).not.toHaveProperty("active");
    expect(build({},"en-US").title).toBe("My working judgments · A starting point");
  });

  it("ignores stale custom inputs and unknown choices when they were not selected", () => {
    const document = build({scope:"unknown",customScope:"Old scope",first:"unknown",ambiguity:"unknown",presentation:"",ownPresentation:"An old presentation",disagreement:"unknown",exception:"",ownException:"An old exception",directions:2.5});
    expect(document.issues).toEqual([]);
    expect(document.source).not.toContain("Old scope");
    expect(document.source).not.toContain("An old exception");
    expect(document.domains).toEqual([]);
  });

  it("retains a scoped standard and its actual option without inventing a motive", () => {
    const document = build({scope:"research",first:"evidence"});
    expect(document.issues).toHaveLength(1);
    const issue = document.issues[0];
    expect(issue.id).toBe("first");
    expect(issue.conditions).toContain("研究与比较");
    expect(issue.conditions).toContain("第一版");
    expect(issue.why).toBe("");
    expect(issue.source).toContain("引导第 1 步");
    expect(issue.source).toContain("引导第 2 步");
    expect(issue.source).toContain(getJourneyCopy("zh").firsts.find(item=>item.id==="evidence")!.detail);
    expect(issue.judgment).not.toContain("所有工作");
  });

  it("does not turn a blank custom scope into a selected domain", () => {
    const document = build({scope:"other",first:"action"});
    expect(document.domains).toEqual([]);
    expect(document.issues[0].conditions).toContain("范围尚未选择");
    expect(document.issues[0].source).toContain("自己写一个");
  });

  it("keeps the exploration condition and lets an explicit open choice supersede an old slider count", () => {
    const three = build({directions:3});
    expect(three.issues[0].judgment).toContain("方向尚未确定时");
    expect(three.issues[0].judgment).toContain("3 个");
    const flexible = build({directions:3,flexibleDirections:true});
    expect(flexible.issues).toEqual([]);
    expect(flexible.source).toContain("暂不固定");
    expect(build({directions:0}).issues).toEqual([]);
    expect(build({directions:4}).issues).toEqual([]);
  });

  it("attaches an exception to exploration before other answers, without adding a universal rule", () => {
    const document = build({first:"action",ambiguity:"sample",directions:3,exception:"hurry"});
    const directions = document.issues.find(issue=>issue.id==="directions")!;
    expect(directions.conditions).toContain("时间紧时");
    expect(directions.judgment).toContain("3 个");
    expect(directions.source).toContain("引导第 7 步");
    expect(document.issues.find(issue=>issue.id==="first")!.conditions).not.toContain("时间紧时");
    expect(document.issues).toHaveLength(3);
  });

  it("moves an exception to the remaining starting judgment when its original target is removed", () => {
    const document = build({first:"action",ambiguity:"sample",directions:2,exception:"research",removed:["directions"]});
    expect(document.issues.map(issue=>issue.id)).toEqual(["first","ambiguity"]);
    expect(document.issues[1].conditions).toContain("关键代价尚不清楚时");
    expect(document.issues[1].source).toContain("引导第 7 步");
  });

  it("preserves an unattached exception as an answer instead of inventing a missing judgment", () => {
    const original = "演示给熟悉领域的同事时，可以减少基础解释。";
    const document = build({exception:"other",ownException:original});
    expect(document.issues).toEqual([]);
    expect(document.source).toContain(original);
    expect(document.source).toContain("尚未对应");
    const unsure = build({first:"action",exception:"unsure"});
    expect(unsure.issues[0].conditions).not.toContain("没有例外");
  });

  it("keeps personal wording and its origin when later edited, and honors deletion", () => {
    const original = "面向新手时，先举例，再给定义。";
    const revision = "解释陌生概念时，先举一个真实例子。";
    const document = build({scope:"other",customScope:"课程设计",presentation:"other",ownPresentation:original,principle:"不要替我补造经历。",edits:{presentation:revision},removed:["principle"]});
    expect(document.issues).toHaveLength(1);
    const issue = document.issues[0];
    expect(issue.id).toBe("presentation");
    expect(issue.judgment).toBe(revision);
    expect(issue.source).toContain(original);
    expect(issue.source).toContain(revision);
    expect(issue.source).toContain("引导第 5 步");
    expect(issue.source).toContain("后续直接修改");
    expect(issue.conditions).toContain("课程设计");
    expect(issue.why).toBe("");
  });

  it("does not silently restore text that the user explicitly cleared", () => {
    expect(build({first:"action",edits:{first:""}}).issues[0].judgment).toBe("");
    expect(build({edits:{first:"A stale edit without an answer"}}).issues).toEqual([]);
    expect(build({first:"action",edits:{first:"Changed"},removed:["first"]}).issues).toEqual([]);
  });

  it("builds a gift directly from answers in either language without a review field", () => {
    const answers: JourneyAnswers = {...blankJourneyAnswers(),scope:"writing",first:"discovery",ambiguity:"questions",directions:2,presentation:"comparison",disagreement:"example",exception:"hurry",principle:"Keep essential context."};
    const before = JSON.stringify(answers);
    for(const lang of ["zh-CN","en-US"]) {
      const document = buildJourneyDocument(answers,lang,coordinate);
      expect(document.issues.map(issue=>issue.id)).toEqual(["first","ambiguity","directions","presentation","disagreement","principle"]);
      expect(document.issues.every(issue=>issue.why==="")).toBe(true);
      expect(document.stage).toBe("draft");
      expect(document.issues[5].source).toContain("Keep essential context.");
      document.issues[0].judgment = "Mutating this output must not change the input";
    }
    expect(JSON.stringify(answers)).toBe(before);
    expect(getJourneyCopy("zh").steps).toHaveLength(9);
    expect(getJourneyCopy("en").steps[8].illustration).toBe("judgment-library");
  });
});
