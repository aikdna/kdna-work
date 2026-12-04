import { test, expect, openWorkTool } from "./fixtures";

// 阶段 1 ② employee roster — the GUI read surface. Four things this spec refuses to let drift:
//   1. More tools opens the roster in Work mode, and KDNA mode hides the entry;
//   2. a list row says name + role + the PINNED model (钉住 ≠ a generic "model:" line);
//   3. the detail shows the routine's newest failure from stored fields, links the pending item
//      into the ONE Inbox queue (highlighted, not copied), and lists the declared channels;
//   4. nothing on the surface writes an employee — creating one is still the CLI's job.

test("More tools opens the roster from Work mode", async ({ page }) => {
  await page.goto("/");
  const row = page.getByTestId("nav-employees");
  await openWorkTool(page, "nav-employees");
  await expect(row).toBeVisible();
  await expect(row).toContainText("Employees");

  // KDNA mode hides it with the other WORK-only rows; the global top tools stay.
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("nav-employees")).toHaveCount(0);
  await expect(page.getByTestId("nav-more-tools")).toHaveCount(0);
  await expect(page.getByTestId("rail-top-notify")).toBeVisible();
  await page.getByTestId("rail-mode-work").click();
  await openWorkTool(page, "nav-employees");
  await expect(page.getByTestId("employee-roster-list")).toBeVisible();
});

test("a row says name + role + the pinned model, and the detail carries the facts", async ({
  page,
}) => {
  await page.goto("/");
  await openWorkTool(page, "nav-employees");

  const ops = page.getByTestId("employee-row-ops-desk");
  await expect(ops).toBeVisible();
  await expect(ops).toContainText("Ops Desk");
  await expect(ops).toContainText("Operate and investigate");
  await expect(ops).toContainText("Pinned");
  await expect(ops).toContainText("anthropic:claude-opus-4-8");
  // The unpinned employee must NOT claim a pin.
  await expect(page.getByTestId("employee-row-cowork-desk")).toContainText("Follows default");

  await ops.click();
  const detail = page.getByTestId("employee-detail");
  await expect(detail).toBeVisible();
  await expect(detail).toContainText("Daily AI News");
  // The newest run's failure reason comes from the run row, not from the UI's imagination.
  await expect(page.getByTestId("employee-routine-failure-task-1")).toContainText("Authentication failed");
  // The persona recommendation is shown as advice, separately from the pin.
  await expect(page.getByTestId("employee-recommended")).toContainText("openai:gpt-5.5");
  // The declared channel is shown as declared.
  await expect(page.getByTestId("employee-channel-0")).toContainText("slack:C0EXAMPLE");
});

test("a pending decision links into the Inbox and lands ON that item", async ({ page }) => {
  await page.goto("/");
  await openWorkTool(page, "nav-employees");
  await page.getByTestId("employee-row-ops-desk").click();
  await page.getByTestId("employee-attention-open-inb-approval-1").click();

  // The ONE Inbox queue, with the linked item highlighted — never a second queue on the roster.
  await expect(page.getByTestId("inbox-tab-pending")).toBeVisible();
  const focused = page.getByTestId("inbox-item-focus");
  await expect(focused).toBeVisible();
  await expect(focused).toContainText("Approve: run_shell");
});

test("the surface offers no employee write control", async ({ page }) => {
  await page.goto("/");
  await openWorkTool(page, "nav-employees");
  await expect(page.getByTestId("employee-roster-list")).toBeVisible();
  await page.getByTestId("employee-row-ops-desk").click();
  await expect(page.getByTestId("employee-detail")).toBeVisible();

  // Scoped to the roster surface: the rail's own rows are not this check's subject.
  const surface = page.getByTestId("employee-roster");
  for (const word of ["Create employee", "Edit", "Save", "Delete", "Archive"]) {
    await expect(surface.getByRole("button", { name: new RegExp(word, "i") })).toHaveCount(0);
  }
  // The only controls are the row toggles, the re-read, and the Inbox link.
  await expect(page.getByTestId("employee-roster-refresh")).toBeVisible();
});

test("an empty roster explains its state and offers employee setup", async ({
  page,
}) => {
  await page.route("**/v1/employees**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ok: true, readonly: true, count: 0, employees: [] }),
    }),
  );
  await page.goto("/");
  await openWorkTool(page, "nav-employees");
  const empty = page.getByTestId("employee-roster-empty");
  await expect(empty).toBeVisible();
  await expect(empty).toContainText("No specialized employees yet");
  await expect(page.getByTestId("employee-create")).toBeHidden();
  await expect(page.getByTestId("employee-roster-list")).toHaveCount(0);
  await page.getByTestId("employee-create-open").click();
  await expect(page.getByTestId("employee-create-name")).toBeFocused();
});

test("an unreachable roster endpoint reads as an error, never as an empty roster", async ({
  page,
}) => {
  await page.route("**/v1/employees**", (route) =>
    route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ ok: false, error: "boom" }),
    }),
  );
  await page.goto("/");
  await openWorkTool(page, "nav-employees");
  await expect(page.getByTestId("employee-roster-error")).toBeVisible();
  await expect(page.getByTestId("employee-roster-empty")).toHaveCount(0);
});
