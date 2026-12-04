import type { Page, WebSocketRoute } from "@playwright/test";
import { test, expect } from "./fixtures";

// Browser UI and real WebSocket API boundary; scripted network, no model or tool execution.
async function controlledSession(page: Page, ready = true) {
  const sockets: { socket: WebSocketRoute; sid: string; frames: Record<string, unknown>[] }[] = [];
  await page.routeWebSocket(/\/ws\/session\//, (socket) => {
    const entry = { socket, sid: new URL(socket.url()).pathname.split("/").pop()!, frames: [] as Record<string, unknown>[] };
    sockets.push(entry);
    socket.onMessage((raw) => entry.frames.push(JSON.parse(String(raw))));
    if (ready) socket.send(JSON.stringify({ type: "ready", data: {
      session_id: entry.sid, mode: "interactive", snapshot: { messages: [], running: false },
    } }));
  });
  await page.goto("/");
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
  await expect.poll(() => sockets.length).toBe(1);
  return sockets;
}

async function choose(page: Page, mode: "Full access" | "Discuss" | "Ask me before each step") {
  await page.getByRole("button", { name: "Mode", exact: true }).click();
  await page.getByTestId("mode-menu").getByText(mode, { exact: true }).click();
}

test("waits for the exact mode confirmation; Enter preserves the draft until confirmed", async ({ page }) => {
  const [entry] = await controlledSession(page);
  await choose(page, "Full access");
  await expect.poll(() => entry.frames.length).toBe(1);
  const request = entry.frames[0];
  expect(request).toMatchObject({ type: "set_mode", mode: "auto", request_id: expect.any(String) });
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Ask me before each step/);
  const draft = page.getByTestId("composer-wrap").getByRole("textbox");
  await draft.fill("keep this task");
  await draft.press("Enter");
  await expect(draft).toHaveValue("keep this task");
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeDisabled();
  expect(entry.frames).toHaveLength(1);
  entry.socket.send(JSON.stringify({ type: "mode_changed", data: { session_id: "foreign", mode: "auto", request_id: request.request_id } }));
  entry.socket.send(JSON.stringify({ type: "assistant_message", data: { text: "foreign frame processed" } }));
  await expect(page.getByText("foreign frame processed", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Ask me before each step/);
  entry.socket.send(JSON.stringify({ type: "mode_changed", data: { session_id: entry.sid, mode: "auto", request_id: request.request_id } }));
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Full access/);
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeEnabled();
  await draft.press("Enter");
  await expect.poll(() => entry.frames.length).toBe(2);
  expect(entry.frames[1]).toMatchObject({ type: "user_message", text: "keep this task" });
});

test("busy rejection keeps the effective mode and keyboard draft; retry gets a new request id", async ({ page }) => {
  const [entry] = await controlledSession(page);
  const draft = page.getByTestId("composer-wrap").getByRole("textbox");
  await draft.fill("do not discard");
  await choose(page, "Full access");
  await expect.poll(() => entry.frames.length).toBe(1);
  entry.socket.send(JSON.stringify({ type: "input_rejected", data: { code: "permission_mode_rejected", session_id: entry.sid,
    mode: "interactive", request_id: entry.frames[0].request_id, message: "Stop the current task before changing permission mode." } }));
  const status = page.getByTestId("permission-mode-status");
  await expect(status).toContainText("Stop the current task");
  await expect(status).toBeFocused();
  await expect(draft).toHaveValue("do not discard");
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Ask me before each step/);
  await choose(page, "Discuss");
  await expect.poll(() => entry.frames.length).toBe(2);
  expect(entry.frames[1].request_id).not.toBe(entry.frames[0].request_id);
  entry.socket.send(JSON.stringify({ type: "mode_changed", data: { session_id: entry.sid, mode: "discuss", request_id: entry.frames[1].request_id } }));
  await expect(status).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Discuss/);
});

test("other-viewer mode broadcasts synchronize, but foreign sessions and invalid modes do not", async ({ page }) => {
  const [entry] = await controlledSession(page);
  entry.socket.send(JSON.stringify({ type: "mode_changed", data: { session_id: entry.sid, mode: "auto", request_id: "other-viewer" } }));
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Full access/);
  entry.socket.send(JSON.stringify({ type: "mode_changed", data: { session_id: "old-session", mode: "discuss", request_id: "old" } }));
  entry.socket.send(JSON.stringify({ type: "mode_changed", data: { session_id: entry.sid, mode: "invented-mode", request_id: "bad" } }));
  entry.socket.send(JSON.stringify({ type: "assistant_message", data: { text: "mode sentinel" } }));
  await expect(page.getByText("mode sentinel", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Full access/);
  expect(entry.frames).toHaveLength(0);
});

test("disconnect clears the pending request; explicit reconnect checks state without replaying it", async ({ page }) => {
  const entries = await controlledSession(page);
  await page.getByTestId("composer-wrap").getByRole("textbox").fill("survive disconnect");
  await choose(page, "Full access");
  await expect.poll(() => entries[0].frames.length).toBe(1);
  entries[0].socket.close();
  await expect(page.getByTestId("permission-mode-status")).toContainText(/your draft is kept/i);
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Reconnect", exact: true }).click();
  await expect.poll(() => entries.length).toBeGreaterThanOrEqual(2);
  await expect(page.getByTestId("permission-mode-status")).toHaveCount(0);
  expect(entries.slice(1).flatMap((entry) => entry.frames)).toEqual([]);
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toHaveValue("survive disconnect");
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Ask me before each step/);
});

test("before ready a selection cannot be queued or a task sent", async ({ page }) => {
  const [entry] = await controlledSession(page, false);
  await choose(page, "Full access");
  await expect(page.getByTestId("permission-mode-status")).toContainText(/your draft is kept/i);
  const draft = page.getByTestId("composer-wrap").getByRole("textbox");
  await draft.fill("wait for initial mode");
  await draft.press("Enter");
  expect(entry.frames).toHaveLength(0);
  await expect(draft).toHaveValue("wait for initial mode");
  entry.socket.send(JSON.stringify({ type: "ready", data: {
    session_id: entry.sid, mode: "interactive", snapshot: { messages: [], running: false },
  } }));
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeEnabled();
  await expect(page.getByTestId("permission-mode-status")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toHaveText(/Ask me before each step/);
});
