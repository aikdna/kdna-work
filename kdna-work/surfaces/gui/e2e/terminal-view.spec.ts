// 终端 as a right-rail view (step 18, D32).
//
// These specs run in a BROWSER, and a browser window has no local shell: `terminalChannel()` is
// "none" there. So the contract this file can hold is the honest one — the tab says this window
// has no terminal and points at the desktop app, and it never draws a console (a console here
// could not run a single command, and §5 forbids exactly that).
//
// The wired-up half (injected shell → real emulator, keystrokes, kill) is asserted in
// `scripts/gui_visual_check.cjs`, and the actual pty in `src-tauri/tests/terminal_pty.rs` — neither
// of which belongs in a browser e2e.
// `test` comes from ./fixtures (not @playwright/test): the hermetic /v1 mock and the fake event
// socket are fixtures, and without them there is no seeded session to open the panel from.
import { expect, openRailView, test } from "./fixtures";

test("the terminal tab is honest in a window that has no local shell", async ({ page }) => {
  await page.goto("/");
  // Same entry as the other rail specs (e2e/access-section.spec.ts): pick the seeded task first,
  // so the panel is reached from a real session surface.
  await page.getByText("Draft the launch note").first().click();
  await openRailView(page, "terminal");

  const panel = page.getByTestId("terminal-unavailable");
  await expect(panel).toBeVisible();
  // The fixture default language is English, the product's is Chinese: pin the MEANING, not one
  // rendering of it (both lines have to be there in either language).
  await expect(panel).toContainText(/这个窗口没有终端|This window has no terminal/);
  await expect(panel).toContainText(/桌面应用|desktop app/);

  // Not the retired placeholder, and above all not a console.
  await expect(page.getByTestId("rail-view-placeholder-terminal")).toHaveCount(0);
  await expect(page.getByTestId("terminal-host")).toHaveCount(0);
  await expect(page.getByTestId("terminal-view")).toHaveCount(0);
  await expect(page.getByTestId("terminal-kill")).toHaveCount(0);
});
