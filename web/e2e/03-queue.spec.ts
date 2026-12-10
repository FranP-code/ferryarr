import { expect, type Page, test } from "@playwright/test";
import { clearActive, fakehost, navTo, openApp } from "./helpers";

// Queue actions in the UI: pause/resume (file, package, global), retry, priority, drag reorder, delete.
test.describe.configure({ mode: "serial" });

async function addPackage(page: Page, name: string, urls: string[]) {
  await navTo(page, "Add");
  await page.getByLabel("Links").fill(urls.join("\n"));
  await page.getByRole("button", { name: "Check links" }).click();
  await expect(page.getByTestId("resolved-file")).toHaveCount(urls.length);
  await page.getByLabel("Package name").fill(name);
  await page.getByRole("button", { name: /^Start/ }).click();
  await expect(page).toHaveURL(/\/$/);
  const pkg = page.getByTestId("package").filter({ hasText: name });
  await expect(pkg).toBeVisible();
  return pkg;
}

test("pause, resume, retry, reorder and remove packages from the queue", async ({ page }, info) => {
  const tag = `${info.project.name}-${Date.now()}`;
  await openApp(page);
  await clearActive(page);
  // Slow, so they stay in flight while we act on them.
  const a = await addPackage(page, `Q-A ${tag}`, [
    `${fakehost}/f/40000000/qa-${tag}-1.bin?rate=200000`,
    `${fakehost}/f/40000000/qa-${tag}-2.bin?rate=200000`,
  ]);
  // B fails fast: every GET answers 503 until the attempts run out (FERRYARR_RETRY_BASE_SECONDS=1 in e2e).
  const b = await addPackage(page, `Q-B ${tag}`, [`${fakehost}/f/1000/qb-${tag}.bin?fail=1000`]);

  // Live speed in the shell while A downloads.
  await expect(a.locator('[data-testid="file"][data-state="downloading"]').first()).toBeVisible();
  const speedEl = page.getByTestId(info.project.name === "mobile" ? "global-speed-mobile" : "global-speed");
  await expect(speedEl).toContainText("/s");

  // File-level pause and resume.
  const f1 = a.getByTestId("file").first();
  await f1.getByRole("button", { name: /^Pause / }).click();
  await expect(f1).toHaveAttribute("data-state", "paused");
  await f1.getByRole("button", { name: /^Resume / }).click();
  await expect(f1).not.toHaveAttribute("data-state", "paused");

  // Package-level pause and resume.
  await a.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(a).toHaveAttribute("data-status", "paused");
  await a.getByRole("button", { name: "Resume", exact: true }).click();
  await expect(a).not.toHaveAttribute("data-status", "paused");

  // Global pause-all and resume.
  const toggle =
    info.project.name === "mobile"
      ? page.getByRole("button", { name: /all downloads/ })
      : page.getByTestId("pause-all");
  await toggle.click();
  await expect(page.getByRole("status").filter({ hasText: "The queue is paused" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Resume queue" })).toBeVisible();
  await (info.project.name === "mobile"
    ? page.getByRole("button", { name: "Resume all downloads" })
    : toggle
  ).click();
  await expect(page.getByRole("button", { name: "Pause queue" })).toBeVisible();

  // B: shows the retry countdown, then fails with its error and offers Retry.
  const bf = b.getByTestId("file").first();
  await expect(bf).toHaveAttribute("data-state", "failed", { timeout: 90_000 });
  await expect(bf.getByTestId("file-error")).toContainText("503");
  await bf.getByRole("button", { name: /^Retry / }).click();
  await expect(page.getByTestId("toast").filter({ hasText: "Retrying" }).first()).toBeVisible();
  await expect(bf).not.toHaveAttribute("data-state", "failed");

  // Priority: B to the top with the menu, then A back to the top by drag and drop (desktop has a handle).
  await b.getByTestId("priority").selectOption("top");
  await expect(page.getByTestId("package").first()).toContainText(`Q-B ${tag}`);
  if (info.project.name === "desktop") {
    await a.getByTestId("drag-handle").hover();
    await page.mouse.down();
    const top = await page.getByTestId("package").first().boundingBox();
    await page.mouse.move((top?.x ?? 0) + 40, (top?.y ?? 0) + 8, { steps: 8 });
    await page.mouse.up();
    // HTML5 DnD from synthetic mouse events isn't reliable in every Chromium (and finished packages from
    // earlier specs can sit in between): fall back to the keyboard handle, one step at a time.
    const first = page.getByTestId("package").first();
    for (let i = 0; i < 20 && !(await first.textContent())?.includes(`Q-A ${tag}`); i++) {
      const before = await a.getAttribute("data-package-id");
      const index = await page
        .getByTestId("package")
        .evaluateAll((els, id) => els.findIndex((el) => el.getAttribute("data-package-id") === id), before);
      await a.getByTestId("drag-handle").focus();
      await page.keyboard.press("ArrowUp");
      await expect
        .poll(() =>
          page
            .getByTestId("package")
            .evaluateAll(
              (els, id) => els.findIndex((el) => el.getAttribute("data-package-id") === id),
              before,
            ),
        )
        .toBeLessThan(index);
    }
    await expect(first).toContainText(`Q-A ${tag}`);
  }

  // Remove both, deleting the files.
  for (const pkg of [a, b]) {
    await pkg.getByRole("button", { name: "Remove", exact: true }).click();
    await pkg.getByRole("button", { name: "Remove and delete files" }).click();
    await expect(pkg).toHaveCount(0);
  }
});

test("the offline banner shows while the live connection is down, and goes once it reconnects", async ({
  page,
}) => {
  // Block the SSE stream before the app loads: it retries with backoff and shows the banner meanwhile.
  await page.route("**/api/v1/events", (route) => route.abort());
  await page.goto("./");
  await expect(page.getByTestId("offline-banner")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("shell")).toHaveAttribute("data-live", "false");
  await page.unroute("**/api/v1/events");
  // The next retry (1, 2, 4, 8 s …) gets through.
  await expect(page.getByTestId("shell")).toHaveAttribute("data-live", "true", { timeout: 40_000 });
  await expect(page.getByTestId("offline-banner")).toHaveCount(0);
});
