import {test, expect, openTurnSources, openWorkTool } from "./fixtures";
import {assertSubpageChrome} from "./subpage-contract";
import {installRealLibraryMock} from "./real-library-mock";

test("the main new-task entry can bind a judgment without replacing its text or attachments", async ({page}) => {
  const asset = {asset_id: "asset:reading-room-fixture", version: "1.0.0", title: "Reading room rules", state: "enabled", source: "local"};
  const selection = {asset_id: asset.asset_id, asset_version: asset.version, judgment_ids: ["judgment:due"]};
  const users: Array<{id: string; text: string; attachments?: unknown[]; judgment?: unknown}> = [];
  await page.routeWebSocket(/\/ws\/session\//, socket => {
    const sessionId = new URL(socket.url()).pathname.split("/").pop();
    const send = (type: string, data: unknown = {}) => socket.send(JSON.stringify({type, data}));
    send("ready", {session_id: sessionId, mode: "interactive", work_judgment_available: true,
      accepted_client_message_ids: [], snapshot: {messages: [], running: false}});
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw));
      if (message.type !== "user_message") return;
      users.push({id: sessionId!, text: message.text, attachments: message.attachments, judgment: message.judgment_selection});
      send("user_message_accepted", {session_id: sessionId, client_message_id: message.client_message_id});
      const evidence = message.judgment_selection ? {
        kdna: {asset_id: asset.asset_id, title: asset.title, version: asset.version},
        work_judgment: {mode: "selected", selection, asset},
      } : {};
      send("turn_start", {input: message.text, client_message_id: message.client_message_id, ...evidence});
      send("assistant_message", {text: "The draft is ready."});
      send("turn_done");
    });
  });
  const library = await installRealLibraryMock(page);
  library.put({...asset,judgments:[{id:"judgment:due",question:"When is a loan due?",
    statement:"A loan due on a closed day may be returned on the next open day."}]});
  await page.goto("/");
  await page.getByTestId("rail-new-task").click();
  const composer = page.locator('.main-chat [data-testid="composer-wrap"]');
  const field = composer.getByRole("textbox");
  const text = "Prepare a short notice.\n" + "Retain the original dates and the whole source description.\n".repeat(5);
  const attachment = {kind: "text", name: "Source.txt", text: "The reading room closes on Friday."};
  await field.fill(text);
  await composer.getByRole("button", {name: "Attach", exact: true}).click();
  const chooserRequested = page.waitForEvent("filechooser");
  await composer.getByRole("button", {name: "Other files", exact: true}).click();
  const chooser = await chooserRequested;
  const offeredTypes = (await chooser.element().getAttribute("accept"))?.split(",");
  expect(offeredTypes).toEqual(expect.arrayContaining([".txt", "text/plain", ".csv"]));
  await chooser.setFiles({name: attachment.name, mimeType: "text/plain", buffer: Buffer.from(attachment.text)});
  await expect(composer.getByText(attachment.name)).toBeVisible();
  await page.getByTestId("work-judgment-panel-toggle").click();
  await page.getByTestId("work-judgment-choose").click();
  await page.getByTestId(`work-multi-fine-${asset.asset_id}@${asset.version}`).click();
  await page.getByTestId("work-select-judgment-judgment:due").check();
  await page.getByTestId("work-judgment-confirm").click();
  await expect(field).toHaveValue(text);
  await expect(composer.getByText(attachment.name)).toBeVisible();
  expect(users).toHaveLength(0);
  await composer.getByRole("button", {name: "Send", exact: true}).click();
  await expect.poll(() => users.length).toBe(1);
  expect(users[0].judgment).toEqual(selection);
  expect(users[0].text).toBe(text.trim());
  expect(users[0].attachments).toEqual([expect.objectContaining(attachment)]);
  const sources = await openTurnSources(page.getByTestId("completed-turn").last());
  await sources.getByTestId("message-kdna").click();
  const reader = page.getByTestId("kdna-real-reader");
  await expect(reader.getByTestId("kdna-reader-entry-judgment")).toBeVisible();
  await reader.getByTestId("kdna-reader-entry-judgment").click();
  await expect(reader.getByRole("option", {name:/When is a loan due/})).toBeVisible();
  expect(library.rawReads).toContainEqual({asset_id:asset.asset_id,version:asset.version});
  await page.getByTestId("rail-mode-work").click();

  await page.keyboard.press("Meta+n");
  await expect(page.getByTestId("work-judgment-panel-toggle")).toBeVisible();
  await expect(page.locator("#session-judgment-panel")).toBeHidden();
  await expect(page.getByTestId("work-judgment-read")).toHaveCount(0);
  await field.fill("Continue with an ordinary task.");
  await composer.getByRole("button", {name: "Send", exact: true}).click();
  await expect.poll(() => users.length).toBe(2);
  expect(users[1].id).not.toBe(users[0].id);
  expect(users[1].judgment).toBe("auto");
});

for (const theme of ["light", "dark"] as const) test(`Work home introductions preserve their primary actions (${theme})`, async ({page}, info) => {
  test.setTimeout(60000);
  await page.setViewportSize({width:1200,height:810});
  await page.addInitScript(value => {
    localStorage.setItem("openwork-language", "zh");
    localStorage.setItem("openwork-theme", value);
  }, theme);
  await page.route("**/v1/kdna/goals?**", route => route.fulfill({json:{ok:true,goals:[]}}));
  await page.route("**/v1/kdna/subagents?**", route => route.fulfill({json:{ok:true,subagents:[]}}));
  await page.route(/\/v1\/employees(?:\?.*)?$/, route => route.fulfill({json:{ok:true,employees:[],count:0}}));
  await page.route(/\/v1\/automations(?:\?.*)?$/, route => route.fulfill({json:{tasks:[]}}));
  await page.goto("/");
  const field=page.locator('.main-chat [data-testid="composer-wrap"] textarea');
  await field.fill("保留这个尚未发送的工作计划");
  await openWorkTool(page, "nav-goals");
  await page.getByTestId("goals-open-work").click();
  await expect(field).toHaveValue("保留这个尚未发送的工作计划");
  for(const size of [{name:"wide",width:1200,height:810},{name:"narrow",width:740,height:680}]) {
    await page.setViewportSize(size);
    for(const id of ["goals","automations","connectors","employees"] as const) {
      await openWorkTool(page, `nav-${id}`);
      const content = id === "connectors"
        ? page.getByRole("navigation", {name:"连接器"})
        : page.getByTestId(`work-home-intro-${id}`);
      await expect(content).toBeVisible();
      if (id === "connectors") await expect(page.getByTestId("connector-hubspot")).toBeVisible();
      else await expect(content.getByRole("heading", {level:2})).not.toBeEmpty();
      await assertSubpageChrome(page,`Work ${id} ${size.name} ${theme}`,"absent");
      expect(await content.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await page.screenshot({path:info.outputPath(`work-${id}-${size.name}-${theme}.png`),animations:"disabled"});
    }
  }
  await expect(page.getByTestId("employee-create")).toBeHidden();
  await page.getByTestId("employee-create-open").click();
  await expect(page.getByTestId("employee-create")).toBeVisible();
  await openWorkTool(page, "nav-automations");
  const templates=page.getByTestId("automation-templates");
  await expect(templates).toBeVisible();
  await expect(templates.getByTestId("qs-template-news")).toBeVisible();
  expect(await templates.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  await page.screenshot({path:info.outputPath(`work-automation-templates-narrow-${theme}.png`),animations:"disabled"});
});
