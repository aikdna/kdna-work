import { test, expect, SETTINGS, mockCompanionReady } from "./fixtures";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";

const owner = {id:"coordinator",name:"课程负责人",role:"coordinator",kind:"agent",status:"active"};
const project = {id:"course",title:"课程发布",goal:"做一套清楚的讲解材料",status:"active",scope:"project",workspace:"/demo/course", coordinator_agent_id:"coordinator",coordinator_may_add_members:true,created_at:0,updated_at:0,archived_at:null,members:[owner],archived_members:[],tasks:{queued:1,accepted:1},queued_tasks:[{id:"slides",title:"制作演示文稿",assignee:"",role_id:""}],interrupted_tasks:[],artifacts:0,needs_you:[],task_items:[{id:"outline",title:"梳理演讲主线",status:"accepted"},{id:"slides",title:"制作演示文稿",status:"queued"}]};

test("compact projects navigate to real detail; remote hub has no dispatcher", async ({page}) => {
 await page.addInitScript(() => {localStorage.setItem("openwork-language","zh");localStorage.setItem("openwork-theme","dark");});
 await mockCompanionReady(page);
 await page.setViewportSize({width:1280,height:860});
 await page.route("**/v1/settings",r=>r.fulfill({json:{...SETTINGS,nav_layout:"flat"}}));
 await page.route("**/v1/projects?**",r=>r.fulfill({json:{ok:true,readonly:true,include_archived:true,team_key:"domain",projects:[project,{...project,id:"weekly",title:"每周内容计划",members:[],tasks:{},queued_tasks:[],task_items:[]}],residents:[],team:[],needs_you_total:0}}));
 await page.route("**/v1/projects/course",r=>r.fulfill({json:{ok:true,assistant_managed:false,project:{...project,tasks:project.task_items.map(item=>({...item,criteria:[],instructions:"沿原需求制作",runs:[]})),artifacts:[]},members:[],tasks:project.tasks,artifacts:0,needs_you:[]}}));
 await page.goto("/");
 const nav=page.getByTestId("project-navigation");
 // 左栏项目展开＝**人**（负责人 ＋ 员工）；任务标题不占左栏一层（活去详情/员工面里看）。
 await expect(nav.getByTestId("project-owner-line")).toBeVisible();
 await expect(nav.getByRole("radiogroup")).toHaveCount(0);
 await expect(page.getByTestId("rail-brand")).toHaveCount(0);
 await expect(page.getByTestId("nav-tasks")).toHaveCount(0);
 const dir=resolve("test-results/sidebar-navigation");mkdirSync(dir,{recursive:true});
 await expect(page.getByTestId("resident-head")).toHaveText("");
 await page.screenshot({path:resolve(dir,"projects.png")});
 await nav.getByRole("button",{name:"课程发布",exact:true}).click();
 await expect(nav.getByTestId("project-owner-line")).toHaveCount(0);
 await nav.getByRole("button",{name:"课程发布",exact:true}).click();
 await nav.getByRole("button",{name:"课程发布 · 项目详情",exact:true}).click();
 await expect(page.getByTestId("project-detail").getByText("制作演示文稿",{exact:true})).toBeVisible();
 await page.getByTestId("rail-top-phone").click();
 await expect(page.getByTestId("tasks-surface")).toBeVisible();
 await expect(page.getByTestId("tasks-compose")).toHaveCount(0);
 await page.screenshot({path:resolve(dir,"phone-and-channels.png")});
 await page.getByTestId("remote-channels").click();
 await expect(page.getByTestId("channels-section")).toBeVisible();
 await page.getByTestId("rail-new-task").click();
 await page.mouse.move(900,500);
 await page.keyboard.press(`${process.platform === "darwin" ? "Meta" : "Control"}+b`);
 await expect(page.getByTestId("topbar-phone")).toBeVisible();
 await expect(page.getByTestId("topbar-cluster").getByLabel("搜索")).toHaveCount(0);
 await expect.poll(() => page.locator(".sidebar").evaluate(el => el.getBoundingClientRect().right)).toBeLessThanOrEqual(0);
 await page.screenshot({path:resolve(dir,"collapsed.png")});
 await page.getByTestId("topbar-phone").click();
 await expect(page.getByTestId("tasks-surface")).toBeVisible();
});
