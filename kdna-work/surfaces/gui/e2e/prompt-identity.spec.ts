import type { WebSocketRoute } from "@playwright/test";
import { test, expect } from "./fixtures";

// Real browser/component/event handlers, scripted network only. These tests prove the GUI
// identity and recovery contract, not backend authorization or real tool execution.
for (const kind of ["approval", "question", "directory", "plan"] as const) {
  test(`${kind}: exact id, rejected response stays actionable, exact acknowledgement closes it`, async ({ page }) => {
    let socket: WebSocketRoute;
    let sid = "";
    const frames: Record<string, unknown>[] = [];
    await page.routeWebSocket(/\/ws\/session\//, (ws) => {
      socket = ws;
      sid = new URL(ws.url()).pathname.split("/").pop()!;
      ws.send(JSON.stringify({ type: "ready", data: {} }));
      ws.onMessage((raw) => frames.push(JSON.parse(String(raw))));
    });
    await page.goto("/");
    await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
    const identity = { prompt_id: `exact-${kind}`, prompt_kind: kind, session_id: sid };
    const event = { approval: "permission_required", question: "question_requested",
      directory: "directory_requested", plan: "plan_proposed" }[kind];
    const data = { ...identity, name: "run_shell", arguments: { command: "echo offline" },
      reason: "Identity-bound request", question: "Identity-bound question?", options: [],
      allow_text: true, path: "/tmp/owned", writable: false, plan: "Identity-bound plan" };
    socket!.send(JSON.stringify({ type: event, data }));
    const act = async () => {
      if (kind === "approval") await page.getByRole("button", { name: "Allow once", exact: true }).last().click();
      if (kind === "question") {
        const input = page.getByPlaceholder("Your answer…");
        await input.fill("always");
        await input.press("Enter");
      }
      if (kind === "directory") await page.locator(".dirreq-card button.primary").click();
      if (kind === "plan") await page.locator(".plan-card button").last().click();
    };
    await act();
    await expect.poll(() => frames.length).toBe(1);
    expect(frames[0]).toMatchObject({ prompt_id: identity.prompt_id,
      type: { approval: "approval", question: "question_response", directory: "directory_response", plan: "plan_response" }[kind] });
    socket!.send(JSON.stringify({ type: "input_rejected", data: { ...identity,
      code: "prompt_response_rejected", message: "Explicit rejection: refresh or retry" } }));
    const error = page.getByTestId("prompt-response-error");
    await expect(error).toBeVisible();
    // Failure is visible beside the input without moving keyboard focus away
    // from the current answer/draft.
    await expect(error).toBeInViewport();
    await expect(error).not.toBeFocused();
    await expect(error.getByRole("button", { name: "Refresh", exact: true })).toBeVisible();
    await act();
    await expect.poll(() => frames.length).toBe(2);
    expect(frames[1].prompt_id).toBe(identity.prompt_id);
    // An acknowledgement for a different ID must not dismiss this card.
    socket!.send(JSON.stringify({ type: "prompt_response_accepted", data: { ...identity, prompt_id: "old", resolution: "allow" } }));
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    await expect(error).toBeVisible();
    if (kind === "question") await expect(page.getByPlaceholder("Your answer…")).toHaveValue("always");
    const resolution = kind === "directory" ? JSON.stringify({ granted: true, path: "/tmp/owned" }) :
      kind === "plan" ? JSON.stringify({ approved: true, mode: "auto" }) : kind === "question" ? "always" : "allow";
    socket!.send(JSON.stringify({ type: "prompt_response_accepted", data: { ...identity, resolution } }));
    await expect(error).not.toBeVisible();
    if (kind === "approval") {
      await expect(page.getByRole("button", { name: "Allow once", exact: true })).toHaveCount(0);
      await page.locator("details.stepgroup summary").click();
      await expect(page.getByText("✓ approved", { exact: true })).toBeAttached();
      socket!.send(JSON.stringify({ type: event, data: { ...data, prompt_id: "declined-next" } }));
      await page.getByRole("button", { name: "Deny", exact: true }).last().click();
      await expect.poll(() => frames.length).toBe(3);
      expect(frames[2]).toMatchObject({ prompt_id: "declined-next", decision: "deny" });
      socket!.send(JSON.stringify({ type: "prompt_response_accepted", data: { ...identity, prompt_id: "declined-next", resolution: "deny" } }));
      const steps = page.locator("details.stepgroup").last();
      if (await steps.getAttribute("open") === null) await steps.locator(":scope > summary").click();
      await expect(page.getByText("✕ declined", { exact: true })).toBeAttached();
    }
    if (kind === "question") await expect(page.getByPlaceholder("Your answer…")).toHaveCount(0);
    if (kind === "directory") await expect(page.locator(".dirreq-card")).toHaveCount(0);
    if (kind === "plan") await expect(page.locator(".plan-card")).toHaveCount(0);
  });
}

test("new question resets local input; missing identity cannot authorize; REST recovery keeps exact id", async ({ page }) => {
  let socket: WebSocketRoute;
  let sid = "";
  const frames: Record<string, unknown>[] = [];
  let pending: object[] = [];
  const resolutions: string[] = [];
  await page.route("**/v1/inbox?**", (route) => route.fulfill({ json: { items: pending } }));
  await page.route("**/v1/inbox/*/resolve", (route) => {
    resolutions.push(route.request().url().split("/").at(-2)!);
    return route.fulfill({ status: 409, json: { ok: false, error: "Already answered elsewhere" } });
  });
  await page.routeWebSocket(/\/ws\/session\//, (ws) => {
    socket = ws;
    sid = new URL(ws.url()).pathname.split("/").pop()!;
    ws.send(JSON.stringify({ type: "ready", data: {} }));
    ws.onMessage((raw) => frames.push(JSON.parse(String(raw))));
  });
  await page.goto("/");
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
  const emit = (id?: string) => socket!.send(JSON.stringify({ type: "question_requested", data: {
    ...(id ? { prompt_id: id } : {}), prompt_kind: "question", session_id: sid,
    question: "Specific question", allow_text: true, options: [],
  } }));
  emit("old");
  await page.getByPlaceholder("Your answer…").fill("answer to old question");
  emit("new");
  await expect(page.getByPlaceholder("Your answer…")).toHaveValue("");
  emit();
  await expect(page.getByTestId("prompt-response-error")).toBeVisible();
  expect(frames).toHaveLength(0);
  pending = [{ id: "restored-exact", session_id: sid, kind: "question", title: "Restored question",
    body: "", state: "pending", resolution: null, inbox: "default", created_at: "", resolved_at: null,
    allow_text: true, options: [] }];
  await page.getByTestId("prompt-response-error").getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(page.getByText("Restored question", { exact: true })).toBeVisible();
  await page.getByPlaceholder("Your answer…").fill("restored answer");
  await page.getByPlaceholder("Your answer…").press("Enter");
  await expect.poll(() => resolutions).toEqual(["restored-exact"]);
  await expect(page.getByTestId("prompt-response-error")).toContainText("Already answered elsewhere");
  await expect(page.getByPlaceholder("Your answer…")).toHaveValue("restored answer");
});

test("an accepted identity arriving before its prompt cannot become actionable later", async ({ page }) => {
  let socket: WebSocketRoute;
  let sid = "";
  const frames: unknown[] = [];
  await page.routeWebSocket(/\/ws\/session\//, (ws) => {
    socket = ws;
    sid = new URL(ws.url()).pathname.split("/").pop()!;
    ws.send(JSON.stringify({ type: "ready", data: {} }));
    ws.onMessage((raw) => frames.push(raw));
  });
  await page.goto("/");
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
  for (const kind of ["approval", "question"] as const) {
    const identity = { prompt_id: `answered-${kind}`, session_id: sid, prompt_kind: kind };
    socket!.send(JSON.stringify({ type: "prompt_response_accepted", data: { ...identity, resolution: "deny" } }));
    socket!.send(JSON.stringify({ type: kind === "approval" ? "permission_required" : "question_requested", data: {
      ...identity, name: "run_shell", arguments: { command: "echo offline" }, reason: "Already answered",
      question: "Already answered?", allow_text: true, options: [],
    } }));
  }
  // Ordered sentinel proves both earlier frames traversed the browser event handler.
  socket!.send(JSON.stringify({ type: "assistant_message", data: { text: "ack-before-prompt processed" } }));
  await expect(page.getByText("ack-before-prompt processed", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Allow once", exact: true })).toHaveCount(0);
  await expect(page.getByPlaceholder("Your answer…")).toHaveCount(0);
  expect(frames).toHaveLength(0);
});
