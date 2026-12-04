// Unattended mode (item 8) — the "Send approvals to Inbox" toggle and its effect on approvals.
// Since §22 the toggle lives at the BOTTOM of the composer's Mode menu (who approves, and when —
// one mental model; the standalone InboxControl left the row). When a session is unattended, an
// approval PARKS to the Inbox instead of surfacing an inline card (the app suppresses the live
// card; the Inbox list itself is covered by inbox.spec.ts). The mocked /v1/sessions/:id/unattended
// is stateful so the toggle persists across a reload.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

// The toggle sits inside the composer's Mode menu (§22).
async function openModeMenu(page) {
  await page.getByRole("button", { name: "Mode", exact: true }).click();
  await expect(page.getByTestId("mode-menu")).toBeVisible();
}

test("attended (default): a tool request surfaces the inline approval card", async ({ page }) => {
  await page.goto("/");
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("please run a tool");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("The coworker wants to run a command.").first()).toBeVisible();
});

test("Send-to-Inbox toggle (in the Mode menu) flips and persists across a reload", async ({
  page,
}) => {
  await page.goto("/");
  await openModeMenu(page);
  const sw = page.getByRole("switch", { name: "Send approvals to Inbox" });
  await expect(sw).toHaveAttribute("aria-checked", "false");
  await sw.click();
  await expect(sw).toHaveAttribute("aria-checked", "true");

  // Reload: the stateful endpoint returns the saved flag, so the toggle reads back on.
  await page.reload();
  await openModeMenu(page);
  await expect(page.getByRole("switch", { name: "Send approvals to Inbox" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
});

test("unattended: a tool request parks (no inline approval card)", async ({ page }) => {
  await page.goto("/");
  await openModeMenu(page);
  await page.getByRole("switch", { name: "Send approvals to Inbox" }).click();
  // The menu's full-screen overlay closes it on any outside click.
  await page.mouse.click(5, 5);

  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("please run a tool");
  await page.getByRole("button", { name: "Send", exact: true }).click();

  // The turn still starts, but the live approval card is suppressed — the prompt is parked to the
  // Inbox instead. Give the (suppressed) card a beat to NOT appear.
  await expect(page.getByText("Echo:").first()).toBeVisible().catch(() => {});
  await expect(page.getByText("The coworker wants to run a command.")).toHaveCount(0);
});

test("answering the live approval never re-flashes its parked Inbox mirror", async ({ page }) => {
  // Every live approval is ALSO parked as a per-session Inbox item (reconnect/remote resolution).
  // Tester catch 2026-07-12: after "Allow once", the polled sessionInbox copy was still pending
  // for up to a poll cycle, so the docked answer-in-context card flashed the SAME request again.
  // The real server parks ONE item and publishes that item's id as the WS prompt identity
  // (coworker/server/manager.py::publish_prompt sets prompt_id = item.id inside the same
  // session), so "the same request" is identifiable by id — and the fix is exactly "an answered
  // prompt id is dropped from the per-session Inbox list"
  // (src/App.tsx::acceptedPrompts + the prompt_response_accepted handler).
  //
  // The mirror served below therefore carries the LIVE prompt's real id, read off the server's
  // own frame. It used to be served with a fabricated id ("mirror-1"), which no client could tie
  // to the live prompt: the stale card then survived until the next poll and the 700ms watch
  // flagged it — an artifact of the stub, not of the product (it was red on 4/4 local runs of the
  // tree that introduced it). Nothing else about this test changed: the watch window, the
  // assertion and the "the stale copy is really loaded first" premise are all still here.
  // Read the live prompt identity off the page's own socket (the fixtures' fake agent is a
  // routeWebSocket mock, so it never shows up as a `page.on("websocket")`; tapping the page's
  // WebSocket sees exactly the frame the app sees, whatever ids the fixture hands out).
  type LivePrompt = { prompt_id: string; session_id: string };
  await page.addInitScript(() => {
    const Original = window.WebSocket;
    window.WebSocket = class extends Original {
      constructor(...args: ConstructorParameters<typeof WebSocket>) {
        super(...args);
        this.addEventListener("message", (event) => {
          try {
            const msg = JSON.parse(String((event as MessageEvent).data));
            if (msg?.type === "permission_required" && msg.data?.prompt_kind === "approval")
              (window as unknown as { __livePrompt?: unknown }).__livePrompt = {
                prompt_id: msg.data.prompt_id,
                session_id: msg.data.session_id,
              };
          } catch {
            // Not JSON (binary frame) — nothing to mirror.
          }
        });
      }
    } as typeof WebSocket;
  });
  const liveNow = async (): Promise<LivePrompt | null> =>
    (await page.evaluate(
      () => (window as unknown as { __livePrompt?: LivePrompt }).__livePrompt ?? null,
    )) as LivePrompt | null;
  let live: LivePrompt | null = null;

  let mirrorResolved = false;
  await page.route(/\/v1\/inbox\?/, async (route) => {
    const q = new URL(route.request().url()).searchParams;
    const sid = q.get("session_id");
    if (!sid || sid === "wp-3" || sid === "ops-1") return route.fallback();
    return route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        items: !live || mirrorResolved
          ? []
          : [
              {
                id: live.prompt_id,
                session_id: sid,
                kind: "approval",
                title: "Run `run_shell`?",
                body: "requires approval",
                state: "pending",
                resolution: null,
                inbox: "default",
                created_at: "2026-07-12 10:00:00",
                resolved_at: null,
              },
            ],
      }),
    });
  });

  await page.goto("/");
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("please run a tool");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("The coworker wants to run a command.").first()).toBeVisible();
  live = await liveNow();
  expect(live).not.toBeNull();

  // Land the stale parked copy in the client's state WHILE the live card is still up — the same
  // refetch the server's inbox write broadcasts, and the premise of the watch below. It is
  // asserted, not assumed: without it a green run could just mean the mirror never loaded.
  const polled = page.waitForResponse((res) => {
    const u = new URL(res.url());
    return u.pathname === "/v1/inbox" && u.searchParams.get("session_id") === live!.session_id;
  });
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("coworker:inbox-changed")));
  const polledBody = await (await polled).json();
  expect(polledBody.items.map((item: { id: string }) => item.id)).toContain(live!.prompt_id);
  // Two frames: the refetch's state update is committed before the decision is sent.
  await page.evaluate(
    () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
  );

  mirrorResolved = true; // server side resolves with the decision; the stale client copy is the bug
  await page.getByRole("button", { name: "Allow once" }).last().click();
  // "Never appears" semantics: pre-fix the stale mirror rendered within a frame of the click and
  // self-cleared a poll later — so a plain toHaveCount(0) would blink green. Watch the window.
  const flashed = await page
    .getByText("Run `run_shell`?")
    .waitFor({ state: "visible", timeout: 700 })
    .then(() => true)
    .catch(() => false);
  expect(flashed).toBe(false);
  await expect(page.getByText("The command ran; 1 file found.")).toBeVisible();
});
