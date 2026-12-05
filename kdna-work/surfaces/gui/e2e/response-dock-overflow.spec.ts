// 930 owner counterexamples (native window): the pending-response area is the one surface that
// shows a decision, so the card inside it has to stay INSIDE it.
//
//   ① A pending approval whose preview is expanded used to outgrow the response area by design:
//      `.conversation-response-dock{max-height:min(38dvh,320px)}` capped the OUTER box while
//      `.approval-prev{max-height:42vh}` capped the INNER preview taller, so the dock scrolled the
//      card's own title and top border out of view ("torn open").
//   ② A session that had a pending response but no messages at all rendered the idle welcome
//      ("What should we produce?" + the three starter chips) stacked above that same card.
//
// These run at the narrow middle column the owner used (1360×900 with the right viewer open).
import {type Page} from '@playwright/test';
import {test, expect, openRailView} from './fixtures';
import path from 'node:path';

const capture = process.env.KDNA_930_CAPTURE || 'test-results/response-dock-overflow';
// The session the fixtures already carry a pending-Inbox approval for (attention badge parity),
// so the parked card path needs no extra HTTP fixture.
const SESSION_ID = 'wp-3';
const SESSION_TITLE = 'Weekly plan 3';
// 40 lines: far past `PREVIEW_LINES` (5), so the card renders "show all 40 lines".
const LINES = 40;
const multiLine = (n: number) =>
  Array.from({length: n}, (_, i) => `step ${i + 1}: verify the staged artifact before publishing it`).join('\n');

type Box = {left: number; top: number; right: number; bottom: number; width: number; height: number};

/** Everything the two counterexamples are judged on, measured in the real layout. */
async function dockSnapshot(page: Page) {
  return page.evaluate(() => {
    const rect = (el: Element | null | undefined): Box | null => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height};
    };
    const dock = document.querySelector<HTMLElement>('.conversation-response-dock');
    const card = dock?.querySelector<HTMLElement>('.conversation-current-responses > *') ?? null;
    const composer = document.querySelector('.composer-dock .composer');
    const head = card?.firstElementChild ?? null;
    const preview = card?.querySelector<HTMLElement>('.approval-prev') ?? null;
    const hitTest = (el: Element | null) => {
      if (!el) return false;
      const r = el.getBoundingClientRect();
      const x = r.left + Math.min(r.width / 2, 12), y = r.top + r.height / 2;
      const hit = document.elementFromPoint(x, y);
      return !!hit && (hit === el || el.contains(hit) || hit.contains(el));
    };
    const buttons = card
      ? [...card.querySelectorAll<HTMLElement>('button')].filter((b) =>
          /^(Allow( once)?|Deny|Authorize this project)$/.test(b.textContent?.trim() || ''),
        )
      : [];
    return {
      dock: rect(dock),
      dockScroll: dock ? {top: dock.scrollTop, height: dock.scrollHeight, client: dock.clientHeight} : null,
      card: rect(card),
      composer: rect(composer),
      cardScroll: card ? {top: card.scrollTop, height: card.scrollHeight, client: card.clientHeight} : null,
      cardHorizontalOverflow: card ? card.scrollWidth - card.clientWidth : null,
      previewHorizontalOverflow: preview ? preview.scrollWidth - preview.clientWidth : null,
      head: rect(head),
      headInsideDock: !!(head && dock && (() => {
        const h = head.getBoundingClientRect(), d = dock.getBoundingClientRect();
        return h.top >= d.top - 1 && h.bottom <= d.bottom + 1 && h.height > 0 && h.width > 0;
      })()),
      preview: rect(preview),
      previewVisible: preview && dock ? Math.max(0, Math.min(preview.getBoundingClientRect().bottom, dock.getBoundingClientRect().bottom)
        - Math.max(preview.getBoundingClientRect().top, dock.getBoundingClientRect().top)) : 0,
      previewText: preview?.textContent?.length ?? 0,
      buttons: buttons.map((b) => ({
        label: b.textContent?.trim() || '',
        rect: rect(b),
        hit: hitTest(b),
        inViewport: (() => {
          const r = b.getBoundingClientRect();
          return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth;
        })(),
      })),
      welcome: {
        intro: !!document.querySelector('[data-testid="session-intro"]'),
        chips: document.querySelectorAll('[data-testid="intro-chips"] button.intro-chip').length,
      },
      viewport: {width: innerWidth, height: innerHeight},
    };
  });
}

const insideDock = (snapshot: Awaited<ReturnType<typeof dockSnapshot>>) => {
  const {dock, card} = snapshot;
  expect(dock, 'the response area must be present').not.toBeNull();
  expect(card, 'the pending card must be inside the response area').not.toBeNull();
  return {
    overflowTop: Math.round(dock!.top - card!.top),
    overflowBottom: Math.round(card!.bottom - dock!.bottom),
    width: Math.round(dock!.width),
  };
};

/** Drag the viewer's edge until the middle column is as narrow as the owner's (≈466px).
 *  The rail's own maximum keeps MIN_CHAT_W of conversation, so this is the real window, not
 *  a forced stylesheet value. */
async function narrowMiddleColumn(page: Page, target = 466) {
  const handle = page.getByTestId('rail-resize-handle');
  const grip = (await handle.boundingBox())!;
  const current = (await dockSnapshot(page)).dock!.width;
  const delta = Math.min(current - 300, Math.max(0, current - target));
  const x = grip.x + grip.width / 2, y = grip.y + Math.min(150, grip.height / 2);
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x - delta, y, {steps: 10});
  await page.mouse.up();
  await expect.poll(async () => Math.round((await dockSnapshot(page)).dock!.width)).toBeLessThanOrEqual(target + 24);
}

/** Push both scrollable boxes inside the response area to their ends — the interaction that used
 *  to tear the card apart by scrolling its own title out of the area. */
async function scrollResponseAreaToEnds(page: Page) {
  await page.evaluate(() => {
    const dock = document.querySelector<HTMLElement>('.conversation-response-dock');
    const card = dock?.querySelector<HTMLElement>('.conversation-current-responses > *');
    for (const el of [dock, card]) if (el) el.scrollTop = el.scrollHeight;
  });
  await page.waitForTimeout(50);
}

function expectCardFits(snapshot: Awaited<ReturnType<typeof dockSnapshot>>, label: string) {
  const overflow = insideDock(snapshot);
  expect(overflow.overflowTop, `${label}: the card top must stay inside the response area`).toBeLessThanOrEqual(1);
  expect(overflow.overflowBottom, `${label}: the card bottom must stay inside the response area`).toBeLessThanOrEqual(1);
  expect(snapshot.headInsideDock, `${label}: the card title row must stay visible`).toBe(true);
  expect(snapshot.buttons.length).toBeGreaterThanOrEqual(2);
  for (const button of snapshot.buttons) {
    expect(button.inViewport, `${label}: ${button.label} must stay in the viewport`).toBe(true);
    expect(button.hit, `${label}: ${button.label} must stay reachable`).toBe(true);
  }
  return overflow;
}

function expectComposerAlignment(snapshot: Awaited<ReturnType<typeof dockSnapshot>>) {
  const {card, composer} = snapshot;
  expect(card).not.toBeNull();
  expect(composer).not.toBeNull();
  expect(card!.width, 'approval width follows the composer').toBeCloseTo(composer!.width, 0);
  expect(card!.left, 'approval and composer share the left edge').toBeCloseTo(composer!.left, 0);
}

test('a live approval stays aligned with the composer in wide and narrow windows', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 900});
  await page.goto('/');
  await page.getByTestId('composer-wrap').getByRole('textbox').fill('please run a tool');
  await page.getByRole('button', {name: 'Send'}).click();
  const response = page.getByTestId('conversation-response-dock');
  await expect(response.getByRole('button', {name: 'Allow once', exact: true})).toBeVisible();

  const wide = await dockSnapshot(page);
  await page.screenshot({path: path.join(capture, 'live-approval-wide.png')});
  expectComposerAlignment(wide);

  await page.setViewportSize({width: 740, height: 720});
  const narrow = await dockSnapshot(page);
  expect(narrow.composer!.width).toBeLessThan(wide.composer!.width);
  expectComposerAlignment(narrow);
  await page.screenshot({path: path.join(capture, 'live-approval-narrow.png')});

  await response.getByRole('button', {name: 'Allow once', exact: true}).click();
  await expect(page.getByText('The command ran; 1 file found.')).toBeVisible();
});

test('an expanded preview keeps the card inside the response area (narrow middle column)', async ({page}) => {
  await page.setViewportSize({width: 1600, height: 900});
  await page.addInitScript(() => {
    localStorage.setItem('openwork-language', 'en');
    localStorage.setItem('openwork-theme', 'light');
  });
  const command = `${multiLine(LINES - 1)}\n${'long-unbroken-path'.repeat(38)}`;
  await page.route((url) => url.pathname === '/v1/inbox', (route) => {
    const q = new URL(route.request().url()).searchParams;
    if (q.get('session_id') !== SESSION_ID || (q.get('state') ?? 'pending') !== 'pending') {
      return route.fulfill({json: {items: []}});
    }
    return route.fulfill({
      json: {
        items: [
          {
            id: 'inb-dock-overflow',
            session_id: SESSION_ID,
            kind: 'approval',
            title: 'Approve: run_shell',
            body: '',
            state: 'pending',
            resolution: null,
            inbox: 'default',
            created_at: '2026-07-01 08:00:00',
            resolved_at: null,
            session_title: SESSION_TITLE,
            session_agent: 'cowork',
            session_workspace: '',
            session_exists: true,
            data: {tool: 'run_shell', arguments: {command}, reason: ''},
          },
        ],
      },
    });
  });

  await page.goto('/');
  await page.getByText(SESSION_TITLE, {exact: true}).first().click();
  await expect(page.locator('.conversation-response-dock')).toContainText('Run a command');
  const wide = await dockSnapshot(page);
  await page.screenshot({path: path.join(capture, 'parked-approval-wide.png')});
  expectComposerAlignment(wide);

  await page.setViewportSize({width: 1360, height: 900});
  // The right viewer open is what narrows the middle column to the owner's ~466px.
  await openRailView(page, 'artifacts');
  await narrowMiddleColumn(page);
  await expect(page.locator('.conversation-response-dock')).toContainText('Run a command');
  await expect(page.locator('.conversation-response-dock .conversation-current-responses > *')).toHaveCount(1);

  const dockWidth = (await dockSnapshot(page)).dock!.width;
  expect(Math.round(dockWidth), 'middle column is the narrow one the owner used').toBeGreaterThan(360);
  expect(Math.round(dockWidth), 'middle column is the narrow one the owner used').toBeLessThanOrEqual(496);

  // Collapsed: the card already fits, and the whole preview is text-clamped.
  const collapsed = await dockSnapshot(page);
  const collapsedText = collapsed.previewText;
  await page.screenshot({path: path.join(capture, 'parked-collapsed-466.png')});
  expectCardFits(collapsed, 'collapsed');

  await page.getByRole('button', {name: `show all ${LINES} lines`}).click();
  await expect(page.getByRole('button', {name: 'show less'})).toBeVisible();

  const expanded = await dockSnapshot(page);
  expectComposerAlignment(expanded);
  expect(expanded.cardHorizontalOverflow).toBeLessThanOrEqual(1);
  expect(expanded.previewHorizontalOverflow).toBeLessThanOrEqual(1);
  const overflow = insideDock(expanded);
  // The evidence the owner asked for: the exact before/after numbers.
  console.log('[response-dock-overflow] expanded', JSON.stringify({
    dock: expanded.dock, dockScroll: expanded.dockScroll, card: expanded.card, cardScroll: expanded.cardScroll,
    head: expanded.head, headInsideDock: expanded.headInsideDock, preview: expanded.preview,
    previewVisible: Math.round(expanded.previewVisible), overflow, buttons: expanded.buttons,
    previewGrew: expanded.previewText > collapsedText,
  }));
  await page.screenshot({path: path.join(capture, 'parked-expanded-466.png')});

  // ① The card — title, border and buttons — stays completely inside the response area.
  expect(expanded.previewVisible, 'the expanded preview must still show readable text').toBeGreaterThan(64);
  expect(expanded.previewText, 'expanding must reveal the hidden lines, not hide content').toBeGreaterThan(collapsedText);
  expectCardFits(expanded, 'expanded');

  // Scrolling the area (and the card) to its end used to scroll the title out — the "torn open"
  // shape the owner saw. The head and the actions must survive it.
  await scrollResponseAreaToEnds(page);
  const scrolled = await dockSnapshot(page);
  console.log('[response-dock-overflow] expanded+scrolled', JSON.stringify({
    dockScroll: scrolled.dockScroll, cardScroll: scrolled.cardScroll, headInsideDock: scrolled.headInsideDock,
    overflow: insideDock(scrolled), buttons: scrolled.buttons,
  }));
  await page.screenshot({path: path.join(capture, 'parked-expanded-scrolled-to-end.png')});
  expectCardFits(scrolled, 'scrolled to end');

  // ② No idle welcome in a session that has a pending response.
  expect(expanded.welcome.intro, 'the idle welcome must not stack above a pending card').toBe(false);
  expect(expanded.welcome.chips).toBe(0);
});

test('the idle welcome still belongs to the new-task entry', async ({page}) => {
  await page.setViewportSize({width: 1360, height: 900});
  await page.addInitScript(() => {
    localStorage.setItem('openwork-language', 'en');
    localStorage.setItem('openwork-theme', 'light');
  });
  await page.goto('/');
  await page.getByTestId('rail-new-task').click();
  await expect(page.getByTestId('session-intro')).toBeVisible();
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
  await expect(page.locator('.conversation-response-dock .conversation-current-responses > *')).toHaveCount(0);
  await page.screenshot({path: path.join(capture, 'new-task-entry-keeps-welcome.png')});
});

test('a live pending approval keeps its card inside the response area too', async ({page}) => {
  await page.setViewportSize({width: 1360, height: 900});
  await page.addInitScript(() => {
    localStorage.setItem('openwork-language', 'en');
    localStorage.setItem('openwork-theme', 'light');
  });
  const command = multiLine(LINES);
  await page.routeWebSocket(/\/ws\/session\//, (ws) => {
    const sid = decodeURIComponent(new URL(ws.url()).pathname.split('/').pop()!);
    const send = (type: string, data: Record<string, unknown> = {}) => ws.send(JSON.stringify({type, data}));
    send('ready', {session_id: sid, mode: 'interactive', snapshot: {messages: [], running: false}});
    ws.onMessage((raw) => {
      const message = JSON.parse(String(raw));
      if (message.type !== 'user_message') return;
      send('turn_start', {input: message.text});
      const args = {command};
      send('tool_proposed', {name: 'run_shell', arguments: args});
      send('permission_required', {
        session_id: sid, prompt_kind: 'approval', prompt_id: `overflow-${sid}`,
        name: 'run_shell', arguments: args, reason: '',
      });
    });
  });
  await page.goto('/');
  await page.getByTestId('rail-new-task').click();
  const input = page.locator('.main-chat textarea').last();
  await input.fill('please run the staged checks');
  await input.press('Enter');
  await expect(page.locator('.conversation-response-dock')).toContainText('Run a command');
  await openRailView(page, 'artifacts');
  await narrowMiddleColumn(page);
  await page.getByRole('button', {name: `show all ${LINES} lines`}).click();
  await expect(page.getByRole('button', {name: 'show less'})).toBeVisible();
  const expanded = await dockSnapshot(page);
  console.log('[response-dock-overflow] live-card', JSON.stringify({
    dock: expanded.dock, dockScroll: expanded.dockScroll, card: expanded.card, cardScroll: expanded.cardScroll,
    headInsideDock: expanded.headInsideDock, previewVisible: Math.round(expanded.previewVisible),
    overflow: insideDock(expanded), buttons: expanded.buttons,
  }));
  const overflow = insideDock(expanded);
  expect(overflow.overflowTop).toBeLessThanOrEqual(1);
  expect(overflow.overflowBottom).toBeLessThanOrEqual(1);
  expect(expanded.headInsideDock).toBe(true);
  expect(expanded.previewVisible).toBeGreaterThan(64);
  for (const button of expanded.buttons) {
    expect(button.inViewport, `${button.label} must stay in the viewport`).toBe(true);
    expect(button.hit, `${button.label} must stay reachable`).toBe(true);
  }
});
