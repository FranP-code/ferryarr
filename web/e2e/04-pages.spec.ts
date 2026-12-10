import { expect, test } from "@playwright/test";
import {
  clearActive,
  expectAccessible,
  expectNoHorizontalOverflow,
  fakehost,
  navTo,
  openApp,
  screenshot,
} from "./helpers";

// Every page: renders, is keyboard-labelled and axe-clean (serious+), has no horizontal overflow, and is
// screenshotted at this project's width (1280 desktop, 390 mobile) into docs/screenshots.
test.describe.configure({ mode: "serial" });

const PAGES = [
  { nav: "Queue", file: "queue", ready: "package" },
  { nav: "Add", file: "add", ready: "resolved-file" },
  { nav: "Needs review", file: "review", ready: null },
  { nav: "History", file: "history", ready: "history-item" },
  { nav: "Hosts", file: "hosts", ready: "host-card" },
  { nav: "Settings", file: "settings", ready: "connection-radarr" },
  { nav: "System", file: "system", ready: "system-commit" },
] as const;

test("each page: accessible, no horizontal overflow, screenshot", async ({ page }, info) => {
  const width = info.project.name === "mobile" ? 390 : 1280;
  const tag = `${info.project.name}-${Date.now()}`;
  await openApp(page);
  await clearActive(page);
  // Something live in the queue for its screenshot: a slow two-file package.
  const api = page.request;
  const created = await api.post("api/v1/packages", {
    data: {
      name: "Pelicula.2024.LATINO.1080p.WEB-DL",
      links: [
        `${fakehost}/f/60000000/Pelicula.2024.LATINO.1080p.part1.rar?rate=400000&t=${tag}`,
        `${fakehost}/f/60000000/Pelicula.2024.LATINO.1080p.part2.rar?rate=250000&t=${tag}`,
      ],
    },
  });
  expect(created.ok()).toBe(true);
  const pkgId = (await created.json()).id;

  // On the e2e stack: one package waiting in Needs review (a file with no episode in its name, for Superman),
  // so the review page is shown with its editor rather than empty.
  let reviewId: number | null = null;
  if (process.env.SONARR_PUBLIC && info.project.name === "desktop") {
    const lib = await (await api.get("api/v1/targets/sonarr/library?q=superman")).json();
    const series = lib.items[0];
    const r = await api.post("api/v1/packages", {
      data: {
        name: "Superman.Especial.Navidad.Latino",
        links: [`${fakehost}/a/Superman.Especial.Navidad.Latino.mkv?cd=1`],
        target: { app: "sonarr", id: series.id },
      },
    });
    reviewId = (await r.json()).id;
    await expect
      .poll(async () => (await (await api.get(`api/v1/packages/${reviewId}`)).json()).import_state, {
        timeout: 120_000,
      })
      .toBe("needs_review");
  }

  for (const p of PAGES) {
    await navTo(page, p.nav);
    await expect(page.getByRole("heading", { level: 1, name: p.nav })).toBeVisible();
    if (p.file === "add") {
      await page
        .getByLabel("Links")
        .fill(
          `Pelicula 2024 [Latino]\nParte 1: ${fakehost}/f/700000000/Pelicula.2024.LATINO.1080p.part1.rar\nParte 2: ${fakehost}/f/650000000/Pelicula.2024.LATINO.1080p.part2.rar\nSubs: ${fakehost}/f/80000/Pelicula.2024.LATINO.srt?status=404`,
        );
      await page.getByRole("button", { name: "Check links" }).click();
    }
    if (p.file === "queue") {
      await expect(page.locator('[data-testid="file"][data-state="downloading"]').first()).toBeVisible();
      await page.waitForTimeout(2500); // let the tide gauge draw a little
    }
    if (p.ready) await expect(page.getByTestId(p.ready).first()).toBeVisible();
    await page.waitForLoadState("networkidle").catch(() => {});
    await expectAccessible(page, `${p.file} @ ${width}`);
    await expectNoHorizontalOverflow(page, `${p.file} @ ${width}`);
    await screenshot(page, `${p.file}-${width}`);
  }

  // Light theme too (one page is enough to prove the toggle, that it's remembered, and its contrast).
  await navTo(page, "Queue");
  const menu = page.getByRole("button", { name: "Menu" });
  if (await menu.isVisible()) await menu.click();
  await page.getByTestId("theme-toggle").locator("visible=true").first().click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(page.getByTestId("shell")).toHaveAttribute("data-live", "true");
  await expect(page.getByTestId("package").first()).toBeVisible();
  await expectAccessible(page, `queue (light) @ ${width}`);
  await screenshot(page, `queue-light-${width}`);
  await page.evaluate(() => localStorage.removeItem("ferryarr.theme"));

  await api.delete(`api/v1/packages/${pkgId}?delete_files=true`);
  if (reviewId) await api.delete(`api/v1/packages/${reviewId}?delete_files=true`);
});
