import { test, expect, SETTINGS, PERSONAS } from "./fixtures";
import { assertSubpageChrome } from "./subpage-contract";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

// Remote task history keeps continuation/takeover/cancel. The phone hub stays
// history-first; F3-2 adds one explicit "New task" entry whose panel requires a
// real judgment selection (or an explicit "do not use judgments") before any POST.
// There is no constant dispatch row/composer on the default surface.

test.beforeEach(async ({page}) => {
  await page.route("**/v1/capabilities", route => route.fulfill({
    json: {
      distribution: "official",
      cloud_identity: { enabled: true },
      companion_edge: {
        state: "ready",
        show_sidebar_entry: true,
        show_assistant_phone_tab: true,
        edge_mode: "sealed",
      },
    },
  }));
});

test("top phone tool remains available across modes and opens remote history", async ({ page }) => {
  await page.goto("/");
  const row = page.getByTestId("rail-top-phone");
  await expect(row).toBeVisible();
  await expect(row).toHaveAttribute("aria-label", "Phone & channels");

  // Phone connections are a global utility, including in KDNA mode.
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("rail-top-phone")).toBeVisible();
  await expect(page.getByTestId("nav-kdna-create")).toBeVisible();
  await expect(page.getByTestId("nav-connectors")).toHaveCount(0);
  await row.click();
  await expect(page.getByTestId("tasks-surface")).toBeVisible();
  await expect(page.getByTestId("tasks-list")).toBeVisible();
  await page.getByTestId("rail-mode-work").click();
  await expect(page.getByTestId("rail-top-phone")).toBeVisible();
  await page.getByTestId("nav-more-tools-summary").click();
  await expect(page.getByTestId("nav-connectors")).toBeVisible();

  await row.click();
  await expect(page.getByTestId("tasks-surface")).toBeVisible();
  await expect(page.getByTestId("tasks-list")).toBeVisible();
});

test("a phone's task shows where it came from, when, and where it stands", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();

  const row = page.getByTestId("task-row-t0123456789ab");
  await expect(row).toBeVisible();
  await expect(row).toHaveAttribute("data-task-source", "mobile");
  await expect(page.getByTestId("task-source-t0123456789ab")).toContainText("单位里的手机");
  await expect(page.getByTestId("task-state-t0123456789ab")).toHaveText("In progress");
  await expect(page.getByTestId("task-time-t0123456789ab")).not.toBeEmpty();
  await expect(page.getByTestId("task-text-t0123456789ab")).toContainText("把今天的待办整理成三条");
});

test("接管 stops the unattended run's claim on the task and the row says so", async ({ page }) => {
  const posts: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/v1/tasks/")) posts.push(req.url());
  });
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId("task-state-t0123456789ab")).toHaveText("In progress");

  await page.getByTestId("task-takeover-t0123456789ab").click();
  await expect(page.getByTestId("task-state-t0123456789ab")).toHaveText("Taken over");
  // A task with an outcome offers neither ending button any more.
  await expect(page.getByTestId("task-takeover-t0123456789ab")).toHaveCount(0);
  await expect(page.getByTestId("task-cancel-t0123456789ab")).toHaveCount(0);
  expect(posts.some((u) => u.endsWith("/takeover"))).toBe(true);
});

test("取消 is the other way a task ends, and it lands on /cancel", async ({ page }) => {
  const posts: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/v1/tasks/")) posts.push(req.url());
  });
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("task-cancel-t0123456789ab").click();
  await expect(page.getByTestId("task-state-t0123456789ab")).toHaveText("Cancelled");
  expect(posts.some((u) => u.endsWith("/cancel"))).toBe(true);
});

test("a task that already ended keeps its outcome and offers only 继续", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  const ended = page.getByTestId("task-row-tfeedface0001");
  await expect(ended).toHaveAttribute("data-task-state", "taken_over");
  await expect(page.getByTestId("task-state-tfeedface0001")).toHaveText("Taken over");
  await expect(page.getByTestId("task-open-tfeedface0001")).toBeVisible();
  await expect(page.getByTestId("task-takeover-tfeedface0001")).toHaveCount(0);
  await expect(page.getByTestId("task-cancel-tfeedface0001")).toHaveCount(0);
});

test("继续 opens the task's own thread in the conversation column", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("task-open-t0123456789ab").click();
  // The surface is gone and the ordinary session view is on screen — one chain, not a task viewer.
  await expect(page.getByTestId("tasks-surface")).toHaveCount(0);
  await expect(page.locator('[data-surface="session"]')).toBeVisible();
  // …and it really IS that thread: the active conversation is the task's own `__task__` session
  // on the persona the backend pinned it to. Asserting only "the task surface disappeared" let a
  // P0 through in which clicking 继续 visibly opened the thread and then bounced back to the
  // previous conversation ~30ms later — both states looked identical to this spec.
  await expect(page.locator('[data-surface="session"]')).toHaveAttribute(
    "data-session",
    "__task__t0123456789ab",
  );
  await expect(page.locator('[data-surface="session"]')).toHaveAttribute("data-agent", "code");
});

// P0 (audit 2026-09-19). Task threads are pinned to the CODE persona server-side, and the code
// surface is opt-IN (factory default: cowork only). The surface-fallback effect that keeps a
// hidden persona off screen used to fire on the task thread too, so 继续 opened `__task__<id>`
// and was dragged back to Cowork ~30ms later — the user's click appeared to do nothing but
// return them to where they already were. The other 继续 spec could not see it: its fixture
// reports `surfaces.code: true` (what a user who ever enabled Code has). This one runs on the
// FACTORY default and watches the thread across time, the way the audit's DOM trace did.
test("继续 keeps a task's thread open when the code surface is off (factory default)", async ({
  page,
}) => {
  // Default surfaces: Cowork only. Same as a fresh install's /v1/settings.
  await page.route("**/v1/settings", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({
      json: { ...SETTINGS, surfaces: { cowork: true, chat: false, code: false } },
    });
  });
  // The persona registry is authoritative when available; disable it too.
  await page.route("**/v1/personas", route => route.fulfill({json: {
    ...PERSONAS, personas: PERSONAS.personas.map(persona =>
      persona.id === "code" ? {...persona, enabled:false} : persona),
  }}));
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("task-open-t0123456789ab").click();

  const shell = page.locator('[data-surface="session"]');
  await expect(shell).toHaveAttribute("data-session", "__task__t0123456789ab");
  await expect(shell).toHaveAttribute("data-agent", "code");
  // The bounce was ~30ms after the open, so one immediate assertion is not enough evidence:
  // hold the state and re-read it after the window the old regression needed to appear.
  await page.waitForTimeout(800);
  await expect(shell).toHaveAttribute("data-session", "__task__t0123456789ab");
  await expect(shell).toHaveAttribute("data-agent", "code");
  await expect(page.getByTestId("tasks-surface")).toHaveCount(0);

  // The thread is not just displayed — it is live. A follow-up turn runs on the task's own
  // session, which is what "继续" promises. The composer is located persona-free (the task
  // thread wears the code form, whose placeholder is not the Cowork one).
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("接着把第 4 条加上");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Echo: 接着把第 4 条加上")).toBeVisible();
  await expect(shell).toHaveAttribute("data-session", "__task__t0123456789ab");
});

test("the phone hub stays history-first and opens creation only on demand", async ({ page }) => {
  const posts: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/v1/tasks")) posts.push(req.url());
  });
  await page.goto("/"); await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId("tasks-input")).toHaveCount(0);
  await expect(page.getByTestId("tasks-create-panel")).toHaveCount(0);
  await expect(page.getByTestId("tasks-create-text")).toHaveCount(0);
  await page.getByTestId("tasks-create-open").click();
  await expect(page.getByTestId("tasks-create-panel")).toBeVisible();
  await expect(page.getByTestId("tasks-create-text")).toBeVisible();
  await expect(page.getByTestId("tasks-create-submit")).toBeDisabled();
  expect(posts).toEqual([]);
  await page.getByTestId("tasks-create-cancel").click();
  await expect(page.getByTestId("tasks-create-panel")).toHaveCount(0);
  await expect(page.getByTestId("tasks-create-text")).toHaveCount(0);
  await page.getByTestId("remote-channels").click();
  await expect(page.getByTestId("channels-section")).toBeVisible();
});

test("choosing a different judgment with the keyboard submits only that judgment", async ({ page }) => {
  await page.route("**/v1/library/assets**", (route) =>
    route.fulfill({ json: { ok: true, assets: [{
      asset_id: "asset:work:e2e", version: "1.0.0", title: "任务判断样例",
      summary: "", domain: "", language: "zh", keywords: [],
      state: "enabled", source: "work-authoring",
    }] } }));
  await page.route("**/v1/library/native-read", (route) =>
    route.fulfill({ json: {
      ok: true, channel: "read_envelope", status: "catalog_only",
      catalog: [
        { judgment_id: "opening", focus: "先做什么？" },
        { judgment_id: "structure", focus: "如何组织正文？" },
      ],
      asset: { asset_id: "asset:work:e2e", asset_version: "1.0.0" },
      tuple: { read: "0.13.3" }, budget: {},
    } }));
  const bodies: unknown[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().endsWith("/v1/tasks")) {
      bodies.push(req.postDataJSON());
    }
  });
  await page.goto("/"); await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("tasks-create-open").click();
  await page.getByTestId("tasks-create-mode-selected").click();
  await page.getByTestId("tasks-create-asset-asset:work:e2e@1.0.0").click();
  await page.getByTestId("tasks-create-text").fill("用这条判断整理一下");
  await expect(page.getByTestId("tasks-create-submit")).toBeDisabled();
  const group = page.getByRole("group", { name: "Choose one judgment" });
  const opening = group.getByRole("radio", { name: /先做什么/ });
  const structure = group.getByRole("radio", { name: /如何组织正文/ });
  await opening.press("Space");
  await expect(opening).toBeChecked();
  await opening.press("ArrowDown");
  await expect(structure).toBeFocused();
  await expect(structure).toBeChecked();
  await expect(opening).not.toBeChecked();
  await page.getByTestId("tasks-create-submit").click();
  await expect(page.getByTestId("tasks-create-panel")).toHaveCount(0);
  await expect(page.getByText("用这条判断整理一下")).toBeVisible();
  expect(bodies).toEqual([{
    text: "用这条判断整理一下",
    selection: {
      asset_id: "asset:work:e2e",
      asset_version: "1.0.0",
      judgment_ids: ["structure"],
    },
  }]);
});

test("creating without judgments sends the explicit none, never legacy", async ({ page }) => {
  const bodies: unknown[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().endsWith("/v1/tasks")) {
      bodies.push(req.postDataJSON());
    }
  });
  await page.goto("/"); await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("tasks-create-open").click();
  await page.getByTestId("tasks-create-text").fill("这条不用判断");
  await page.getByTestId("tasks-create-mode-none").click();
  await expect(page.getByTestId("tasks-create-none-note")).toBeVisible();
  await page.getByTestId("tasks-create-submit").click();
  await expect(page.getByTestId("tasks-create-panel")).toHaveCount(0);
  expect(bodies).toEqual([{ text: "这条不用判断", selection: "none" }]);
});

test("a first task keeps its selected judgment through folder cancellation and one submission", async ({ page }) => {
  const asset = { asset_id: "asset:work:e2e", version: "1.0.0", title: "Meeting guidelines", state: "enabled", source: "local" };
  const draft = "Read the meeting agenda";
  const folder = "/work/meetings";
  await page.route("**/v1/tasks", route => route.request().method() === "GET"
    ? route.fulfill({ json: { ok: true, tasks: [], counts: {}, pending: [], running: [], desktop_workspace: null } })
    : route.fallback());
  await page.route("**/v1/library/assets**", route =>
    route.fulfill({ json: { ok: true, assets: [asset] } }));
  await page.route("**/v1/library/native-read", route => route.fulfill({ json: {
    ok: true, channel: "read_envelope", status: "catalog_only",
    catalog: [{ judgment_id: "opening", focus: "Opening time" }],
  } }));
  const posts: unknown[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && request.url().endsWith("/v1/tasks")) posts.push(request.postDataJSON());
  });

  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("tasks-create-open").click();
  await page.getByTestId("tasks-create-text").fill(draft);
  await page.getByTestId("tasks-create-mode-selected").click();
  await page.getByTestId(`tasks-create-asset-${asset.asset_id}@${asset.version}`).click();
  const judgment = page.getByRole("radio", { name: /Opening time/ });
  await judgment.check();
  const submit = page.getByTestId("tasks-create-submit");
  const choose = page.getByTestId("tasks-create-workspace");
  await expect(submit).toBeDisabled();
  await choose.click();
  await page.getByTestId("task-workspace-path").fill(folder);
  await page.getByTestId("task-workspace-cancel").click();
  await expect(page.getByTestId("tasks-create-text")).toHaveValue(draft);
  await expect(judgment).toBeChecked();
  await expect(submit).toBeDisabled();
  expect(posts).toHaveLength(0);

  await choose.click();
  await page.getByTestId("task-workspace-path").fill(folder);
  await page.getByTestId("task-workspace-select").click();
  await expect(submit).toBeEnabled();
  expect(posts).toHaveLength(0);
  await submit.click();
  await expect(page.getByTestId("tasks-create-panel")).toHaveCount(0);
  expect(posts).toEqual([{
    text: draft, workspace: folder,
    selection: { asset_id: asset.asset_id, asset_version: asset.version, judgment_ids: ["opening"] },
  }]);
});

test("task detail shows persisted evidence, survives reload and re-reads the body", async ({ page }) => {
  const fixture = readFileSync(new URL(
    "../../../tests/fixtures/native-060-samples/kdna-code-review-system-1.0.2.zh-CN.kdna",
    import.meta.url,
  ));
  const assetId = "asset:code-review-system";
  const assetVersion = "1.0.2";
  const assetTitle = "「代码审查」判断系统";
  const digest = `sha256:${createHash("sha256").update(fixture).digest("hex")}`;
  const detail = {
    task_id: "t0123456789ab", item_id: "task:t0123456789ab",
    session_id: "__task__t0123456789ab", text: "把今天的待办整理成三条",
    state: "answered", source: "desktop", source_label: "", device_id: "", device_name: "",
    created_at: "2026-09-19T06:00:00+00:00", started_at: "", finished_at: "",
    result: "", error: "", failure_kind: "", attempts: 1,
    handled_by: "", handled_at: "", answered_by: "", answered_via: "",
    session_workspace: "/w", session_agent: "code",
    judgment: {
      mode: "selected", legacy: false, explicit: true,
      selection: { asset_id: assetId, asset_version: assetVersion, judgment_ids: ["*"] },
      asset: { asset_id: assetId, version: assetVersion, title: assetTitle,
        state: "enabled", asset_sha256: digest },
      read: { channel: "read_envelope", status: "ready",
        snapshot_id: "section-snapshot:e2e", receipt: { receipt_id: "retained-receipt:e2e" },
        tuple: { read: "0.13.3" }, budget: { limit_bytes: 1000000 }, diagnostics: [],
        body_bytes: 1234, asset_sha256: digest },
      hashes: { content_sha256: "sha256:content-e2e",
        prepared_block_sha256: "sha256:block-e2e", bytes: 13926 },
      attempts: [{ n: 1, at: "2026-09-19T06:00:00+00:00",
        session_id: "__task__t0123456789ab", mode: "selected",
        content_sha256: "sha256:content-e2e",
        prepared_block_sha256: "sha256:block-e2e", bytes: 13926,
        read: { channel: "read_envelope", status: "ready",
          snapshot_id: "section-snapshot:e2e", receipt_id: "retained-receipt:e2e" } }],
    },
  };
  await page.route("**/v1/tasks/t0123456789ab", (route) =>
    route.fulfill({ json: { ok: true, task: detail } }));
  const reads: string[] = [];
  await page.route(`**/v1/library/assets/${encodeURIComponent(assetId)}/${assetVersion}/raw-bytes`, route => {
    reads.push(route.request().method());
    return route.fulfill({contentType: "application/octet-stream", body: fixture});
  });

  await page.goto("/"); await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("task-detail-t0123456789ab").click();
  await expect(page.getByTestId("task-detail-mode")).toContainText("Judgments selected");
  await expect(page.getByTestId("task-detail-asset-id")).toHaveText(assetId);
  await expect(page.getByTestId("task-detail-block-sha")).toHaveText("sha256:block-e2e");
  await expect(page.getByTestId("task-detail-attempt-1")).toContainText("section-snapshot:e2e");
  await page.getByTestId("task-detail-body-open").click();
  await expect.poll(() => reads.length).toBeGreaterThan(0);
  await expect(page.getByTestId("kdna-real-reader")).toContainText(assetTitle, {timeout: 15000});
  const firstOpenReads = reads.length;

  await page.reload();
  await page.getByTestId("rail-top-phone").click();
  await page.getByTestId("task-detail-t0123456789ab").click();
  await expect(page.getByTestId("task-detail-block-sha")).toHaveText("sha256:block-e2e");
  await expect(page.getByTestId("task-detail-attempt-1")).toContainText("section-snapshot:e2e");
  await page.getByTestId("task-detail-body-open").click();
  await expect.poll(() => reads.length).toBeGreaterThan(firstOpenReads);
  await expect(page.getByTestId("kdna-real-reader")).toContainText(assetTitle, {timeout: 15000});
  expect(reads.every(method => method === "GET")).toBe(true);
});

test("a binding execution failure is shown with its code and no success", async ({ page }) => {
  const base = {
    task_id: "t0123456789ab", item_id: "task:t0123456789ab",
    session_id: "__task__t0123456789ab", text: "把今天的待办整理成三条",
    state: "failed", source: "desktop", source_label: "", device_id: "", device_name: "",
    created_at: "2026-09-19T06:00:00+00:00", started_at: "", finished_at: "",
    result: "", failure_kind: "kdna_binding_unavailable",
    error: "KDNA_TASK_BINDING_ASSET_CHANGED: the selected asset file changed",
    attempts: 0, handled_by: "", handled_at: "", answered_by: "", answered_via: "",
    session_workspace: "/w", session_agent: "code",
  };
  await page.route("**/v1/tasks/t0123456789ab", (route) =>
    route.fulfill({ json: { ok: true, task: { ...base, judgment: {
      mode: "selected", legacy: false, explicit: true,
      selection: { asset_id: "asset:work:e2e", asset_version: "1.0.0", judgment_ids: ["opening"] },
      asset: { asset_id: "asset:work:e2e", version: "1.0.0", title: "任务判断样例",
        state: "enabled", asset_sha256: "sha256:aaaaaaaa" },
      read: { channel: "read_envelope", status: "ready",
        snapshot_id: "section-snapshot:e2e", receipt: { receipt_id: "retained-receipt:e2e" } },
      hashes: { content_sha256: "sha256:content-e2e",
        prepared_block_sha256: "sha256:block-e2e", bytes: 13926 },
      attempts: [],
    } } } }));
  await page.route("**/v1/tasks", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({ json: {
      ok: true, tasks: [base], counts: { failed: 1 }, pending: [], running: [],
    } });
  });
  await page.goto("/"); await page.getByTestId("rail-top-phone").click();
  const listSummary = page.getByTestId("task-error-summary-t0123456789ab");
  await expect(listSummary).toContainText(
    "The judgment binding is unavailable: this task did not run",
  );
  await expect(listSummary).toContainText("KDNA_TASK_BINDING_ASSET_CHANGED");
  await expect(listSummary).not.toContainText("the selected asset file changed");
  await expect(page.getByTestId("task-error-raw-t0123456789ab")).toContainText(
    "the selected asset file changed",
  );

  await page.getByTestId("task-detail-t0123456789ab").click();
  const detailFailure = page.getByTestId("task-detail-binding-failure");
  await expect(detailFailure).toContainText("this task did not run");
  await expect(detailFailure).not.toContainText("the selected asset file changed");
  await expect(page.getByTestId("task-detail-failure-code")).toHaveText("KDNA_TASK_BINDING_ASSET_CHANGED");
  await expect(page.getByTestId("task-detail-failure-raw")).toContainText(
    "the selected asset file changed",
  );
  await expect(page.getByTestId("task-detail-result")).toHaveCount(0);
});

test("a refused file operation stays visibly unexecuted in the list and task detail", async ({ page }) => {
  const task = {
    task_id: "t0123456789ab", item_id: "task:t0123456789ab", session_id: "__task__t0123456789ab",
    text: "Save the notice", state: "failed", source: "desktop", created_at: "2026-09-19T06:00:00+00:00",
    result: "The notice is saved", failure_kind: "approval_denied", session_workspace: "/w", session_agent: "code",
  };
  await page.route("**/v1/tasks/t0123456789ab", (route) =>
    route.fulfill({ json: { ok: true, task } }));
  await page.route("**/v1/tasks", (route) => route.fulfill({ json: {
    ok: true, tasks: [task], counts: { failed: 1 }, pending: [], running: [],
  } }));
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId("task-state-t0123456789ab")).toHaveText("Approval denied");
  await expect(page.getByTestId("task-error-t0123456789ab")).toContainText("The file operation did not run");
  await expect(page.getByText(task.result)).toHaveCount(0);

  await page.getByTestId("task-detail-t0123456789ab").click();
  await expect(page.getByTestId("task-detail-state")).toHaveText("Approval denied");
  await expect(page.getByTestId("task-detail-failure")).toContainText("start a new task");
  await expect(page.getByTestId("task-detail-result")).toHaveCount(0);
});

test("an answer stays readable alongside a refused optional file operation", async ({ page }) => {
  const taskId = "t0123456789ab";
  const task = {
    task_id: taskId, item_id: `task:${taskId}`, session_id: `__task__${taskId}`,
    text: "Check when the east gate opens", state: "answered", source: "desktop",
    created_at: "2026-09-19T06:00:00+00:00", result: "The east gate opens at 17:40.",
    file_operation_denied: true, session_workspace: "/w", session_agent: "code",
  };
  await page.route(`**/v1/tasks/${taskId}`, route => route.fulfill({ json: { ok: true, task } }));
  await page.route("**/v1/tasks", route => route.fulfill({ json: {
    ok: true, tasks: [task], counts: { answered: 1 }, pending: [], running: [],
  } }));
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  const row = page.getByTestId(`task-row-${taskId}`);
  await expect(row.getByTestId(`task-state-${taskId}`)).toHaveText("Replied");
  await expect(row).toContainText(task.result);
  await expect(row).toContainText("One file operation lacked approval and did not run.");
  await row.getByTestId(`task-detail-${taskId}`).click();
  await expect(page.getByTestId("task-detail-state")).toHaveText("Replied");
  await expect(page.getByTestId("task-detail-result")).toHaveText(task.result);
  await expect(page.getByTestId("task-detail")).toContainText("One file operation lacked approval and did not run.");
});

test("a parked dispatch can stop and still open the recorded file version", async ({ page }) => {
  const taskId = "t0123456789ab";
  const sessionId = `__task__${taskId}`;
  const pending_prompt = {id: "overwrite", kind: "approval", path: "notice.md", overwrite: true};
  const saved_artifacts = [{path: "notice.md", name: "notice.md", kind: "markdown", history_status: "recorded"}];
  let cancellations = 0;
  const record = () => ({
    task_id: taskId, session_id: sessionId, text: "Prepare the meeting notice",
    source: "desktop", state: cancellations ? "cancelled" : "running", result: "",
    judgment: {mode: "none"}, saved_artifacts, ...(cancellations ? {} : {pending_prompt}),
  });
  await page.route("**/v1/tasks", route => route.fulfill({json: {tasks: [record()]}}));
  await page.route(`**/v1/tasks/${taskId}`, route => route.fulfill({json: {ok: true, task: record()}}));
  await page.route(`**/v1/tasks/${taskId}/cancel`, route => {
    cancellations++;
    return route.fulfill({json: {ok: true, changed: true, task: record()}});
  });
  await page.route(`**/v1/sessions/${sessionId}/artifacts/read?*`, route => {
    expect(new URL(route.request().url()).searchParams.get("history")).toBe("true");
    return route.fulfill({json: {ok: true, path: "notice.md", kind: "markdown",
      historical: true, content: "# The saved notice\nSunday 15:00–16:30."}});
  });

  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId(`task-state-${taskId}`)).toHaveText("Waiting for approval");
  await page.getByTestId(`task-detail-${taskId}`).click();
  await expect(page.getByText("Overwriting notice.md requires your approval.")).toBeVisible();
  await assertSubpageChrome(page, "parked task", "required");
  await page.getByRole("button", {name: "notice.md", exact: true}).click();
  await expect(page.getByText("Sunday 15:00–16:30.")).toBeVisible();
  await assertSubpageChrome(page, "saved task file", "required");
  await page.getByRole("button", {name: "Back to task details"}).click();
  await page.getByRole("button", {name: "Stop further work"}).click();
  await expect(page.getByTestId("task-detail-state")).toHaveText("Cancelled");
  await expect(page.getByRole("button", {name: "View pending request"})).toHaveCount(0);
  await expect(page.getByTestId("task-detail-result")).toHaveCount(0);
  await page.getByRole("button", {name: "notice.md", exact: true}).click();
  await expect(page.getByText("Sunday 15:00–16:30.")).toBeVisible();
  expect(cancellations).toBe(1);
});

test("nothing dispatched says so instead of showing an empty rail", async ({ page }) => {
  await page.route("**/v1/tasks**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ok: true, tasks: [], counts: {}, pending: [], running: [] }),
    }),
  );
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId("tasks-empty")).toBeVisible();
  await expect(page.getByTestId("tasks-list")).toHaveCount(0);
});

test("an unreachable tasks endpoint reads as an error, never as 'nothing dispatched'", async ({
  page,
}) => {
  await page.route("**/v1/tasks**", (route) =>
    route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ ok: false, error: "boom" }),
    }),
  );
  await page.goto("/");
  await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId("tasks-error")).toBeVisible();
  await expect(page.getByTestId("tasks-empty")).toHaveCount(0);
});
