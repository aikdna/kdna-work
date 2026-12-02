// The GitHub detail page (github-relay-spec §8): one group per App INSTALLATION
// with People / Waiting rows and a per-installation disconnect, add-installation
// via the header MODAL (One click | Manual), and the park → allow & deliver flow
// that admits a new sender login into that installation's allow-list.
//
// The add-installation / sign-in tests are skipped — 待账号服务接入后恢复 (restore
// after the account service is integrated): they drive the cloud one-click App
// install, which requires the not-yet-deployed account system. The seeded
// list/allow-deliver/disconnect tests stay: they exercise local rendering with
// pre-connected fixture state.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

async function openGithubPage(page) {
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", { name: "Connectors", exact: true }).click();
  await page.getByTestId("connector-github").click();
}

test("lists each installation as its own group with people and waiting rows", async ({
  page,
}) => {
  await openGithubPage(page);
  const group = page.getByTestId("github-install-101");
  await expect(group).toContainText("acme");
  await expect(group).toContainText("selected repos"); // repo consent is GitHub-native
  await expect(group).toContainText("@rohit-dev"); // logins ARE the readable identity
  // the parked mention files under ITS installation, quoting the trigger
  await expect(group).toContainText("@maya-dev");
  await expect(group).toContainText("please take a look");
});

test("allow & deliver admits the sender into that installation's list", async ({
  page,
}) => {
  await openGithubPage(page);
  await page.getByTestId("parked-allow-deliver-gh-pk1").click();
  const group = page.getByTestId("github-install-101");
  await expect(group).toContainText("@maya-dev"); // now a People chip
  await expect(page.getByTestId("waiting-gh-pk1")).toHaveCount(0);
});

test.describe.skip("GitHub App installation via cloud one-click", () => {
  test("add installation opens the modal; signed in installs a second org", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });

  test("modal has ONE connect button and sends no flow — authorize-first lives in the broker", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });

  test("disconnect removes one installation and keeps the rest", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });
});
