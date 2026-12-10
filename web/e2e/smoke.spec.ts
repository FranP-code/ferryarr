import { expect, test } from "@playwright/test";

const fakehost = process.env.FAKEHOST_URL ?? "http://fakehost:8080";

test("add links, watch them download live, then see the system page", async ({ page }, testInfo) => {
  const tag = `${testInfo.project.name}-${Date.now()}`;
  // Throttled so the queue shows live progress before finishing.
  const urls = [
    `${fakehost}/f/3000000/ui-${tag}-one.bin?rate=1500000`,
    `${fakehost}/f/2000000/ui-${tag}-two.bin?rate=1000000&cd=1&cd_name=ui-${tag}-Dos%20(Latino).mkv`,
  ];

  await page.goto("./");
  await expect(page.getByTestId("live-status")).toHaveText("Live");

  await page.getByRole("link", { name: "Add" }).click();
  await expect(page).toHaveURL(/\/add$/);
  await page
    .getByLabel("Links")
    .fill(`Here are the parts:\n- ${urls[0]}\n- <a href="${urls[1]}">two</a>\n${urls[0]}`);
  await page.getByRole("button", { name: "Check links" }).click();

  const files = page.getByTestId("resolved-file");
  await expect(files).toHaveCount(2);
  await expect(page.getByTestId("host-badge").first()).toHaveAttribute("data-plugin", "http");
  await expect(files.nth(1)).toContainText(`ui-${tag}-Dos (Latino).mkv`);
  await expect(files.nth(0)).toContainText("online");
  await page.getByLabel("Package name").fill(`UI smoke ${tag}`);
  await page.getByRole("button", { name: /Start 2 files/ }).click();

  // Back on the queue without a reload: SSE drives every update from here on.
  await expect(page).toHaveURL(/\/$/);
  const pkg = page.getByTestId("package").filter({ hasText: `UI smoke ${tag}` });
  await expect(pkg).toBeVisible();
  await expect(pkg.getByTestId("file")).toHaveCount(2);
  await expect(pkg.locator('[data-testid="file"][data-state="downloading"]').first()).toBeVisible();
  const firstProgress = await pkg.getByRole("progressbar").first().getAttribute("aria-valuenow");
  await expect
    .poll(async () => Number(await pkg.getByRole("progressbar").first().getAttribute("aria-valuenow")))
    .toBeGreaterThan(Number(firstProgress));
  await expect(pkg).toHaveAttribute("data-status", "done", { timeout: 60_000 });
  await expect(pkg.getByTestId("package-status")).toHaveText("done");
  await expect(pkg.locator('[data-testid="file"][data-state="done"]')).toHaveCount(2);
  // No archives in this package: extraction is skipped and no post-state line is shown.
  await expect(pkg.getByTestId("post-state")).toHaveCount(0);

  await page.getByRole("link", { name: "System" }).click();
  await expect(page.getByTestId("system-commit")).not.toBeEmpty();
  if (process.env.EXPECT_COMMIT) {
    await expect(page.getByTestId("system-commit")).toHaveText(process.env.EXPECT_COMMIT);
  }

  // Clean up so repeated runs and the other viewport start from a tidy queue.
  await page.getByRole("link", { name: "Queue" }).click();
  await pkg.getByRole("button", { name: "Remove" }).click();
  await pkg.getByRole("button", { name: "Remove and delete files" }).click();
  await expect(pkg).toHaveCount(0);
});
