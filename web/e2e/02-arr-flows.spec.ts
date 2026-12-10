import { expect, test } from "@playwright/test";
import { arrApi, fakehost, navTo, openApp } from "./helpers";

// The *arr flows, done in the UI against the real Radarr and Sonarr of the e2e stack. They run after
// tests/e2e/arr_driver.py, which added Big Buck Bunny (with a file by now) and Superman (1941) (S01E01-E03
// imported). Each flow imports into the real apps, so it runs once (desktop project), in order.
const LANG = "Spanish (Latino)";
const EP4 = "Superman.1941.S01E04.Billion.Dollar.Limited.720p.WEB-DL.Latino.x264-FERRY.mkv";
const SPECIAL = "Superman.Especial.Navidad.Latino.mkv";
const MOVIE = "Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv";

test.describe.configure({ mode: "serial" });
test.beforeEach(({ page: _page }, info) => {
  test.skip(info.project.name !== "desktop", "imports run once, on desktop");
});
test.skip(!process.env.SONARR_PUBLIC, "needs the e2e stack's real Radarr/Sonarr");

async function episodesWithFile(): Promise<string[]> {
  const sonarr = await arrApi("sonarr");
  if (!sonarr) return [];
  const series = await (await sonarr.get("series")).json();
  const superman = series.find((s: { tvdbId: number }) => s.tvdbId === 102621);
  const eps = await (await sonarr.get(`episode?seriesId=${superman.id}`)).json();
  return eps
    .filter((e: { hasFile: boolean }) => e.hasFile)
    .map((e: { seasonNumber: number; episodeNumber: number }) => `${e.seasonNumber}x${e.episodeNumber}`);
}

test("Add → download → auto-import into Sonarr, all in the UI", async ({ page }) => {
  await openApp(page);
  await navTo(page, "Add");
  await page.getByLabel("Links").fill(`Capitulo 4:\n${fakehost}/a/${EP4}`);
  await page.getByRole("button", { name: "Check links" }).click();
  await expect(page.getByTestId("resolved-file")).toHaveCount(1);
  await expect(page.getByTestId("resolved-file")).toContainText("online");

  // Target picker: search the library, see the poster tile, use the series.
  await page.getByLabel("Target app").selectOption("sonarr");
  await page.getByLabel("Search title").fill("superman");
  await page.getByRole("button", { name: "Search library" }).click();
  const result = page.getByTestId("target-result").filter({ hasText: "Superman" }).first();
  await expect(result).toContainText("episodes on disk");
  await result.getByRole("button", { name: "Use" }).click();
  await expect(page.getByTestId("target-picked")).toContainText("Superman");

  await expect(page.getByLabel("Language")).toHaveValue(LANG);
  await page.getByLabel("Package name").fill("UI Superman S01E04");
  // The keyboard shortcut starts it once the links are checked.
  await page.getByLabel("Package name").press("Control+Enter");

  await expect(page).toHaveURL(/\/$/);
  const pkg = page.getByTestId("package").filter({ hasText: "UI Superman S01E04" });
  await expect(pkg.getByTestId("target-title")).toContainText("Superman");
  await expect(pkg.getByTestId("target-line")).toHaveAttribute("data-import-state", "imported", {
    timeout: 120_000,
  });
  await expect.poll(episodesWithFile, { timeout: 30_000 }).toContain("1x4");

  // History shows where it went.
  await navTo(page, "History");
  const item = page.getByTestId("history-item").filter({ hasText: "UI Superman S01E04" });
  await expect(item).toHaveAttribute("data-outcome", "imported");
  await item.getByRole("button", { name: "UI Superman S01E04" }).click();
  await expect(item.getByTestId("history-detail")).toContainText("/data/tv/Superman (1941)/");
  await page.getByLabel("Search history").fill("S01E04");
  await expect(page.getByTestId("history-item")).toHaveCount(1);
  await page.getByTestId("history-filter-failed").click();
  await expect(page.getByTestId("history-item").filter({ hasText: "UI Superman S01E04" })).toHaveCount(0);
});

test("Needs review: pick the episode in the UI, then import", async ({ page, baseURL }) => {
  await openApp(page);
  await navTo(page, "Add");
  await page.getByLabel("Links").fill(`${fakehost}/a/${SPECIAL}`);
  await page.getByRole("button", { name: "Check links" }).click();
  await expect(page.getByTestId("resolved-file")).toHaveCount(1);
  await page.getByLabel("Target app").selectOption("sonarr");
  await page.getByLabel("Search title").fill("superman");
  await page.getByRole("button", { name: "Search library" }).click();
  await page
    .getByTestId("target-result")
    .filter({ hasText: "Superman" })
    .first()
    .getByRole("button", { name: "Use" })
    .click();
  await page.getByLabel("Package name").fill("UI Superman especial");
  await page.getByRole("button", { name: /Start 1 file/ }).click();

  const pkg = page.getByTestId("package").filter({ hasText: "UI Superman especial" });
  await expect(pkg.getByTestId("target-line")).toHaveAttribute("data-import-state", "needs_review", {
    timeout: 120_000,
  });
  await expect(page.getByTestId("review-count")).toBeVisible();
  await pkg.getByRole("button", { name: "Review" }).click();
  await expect(page).toHaveURL(/\/review$/);

  const review = page.getByTestId("review-package").filter({ hasText: "UI Superman especial" });
  await expect(review.getByTestId("review-problems")).toContainText("no episode match");
  const importButton = review.getByRole("button", { name: "Import", exact: true });
  await expect(importButton).toBeDisabled();
  const file = review.getByTestId("review-file").filter({ hasText: SPECIAL });
  await expect(file.getByTestId("language-select")).toHaveValue(LANG);
  await file.getByTestId("season-select").selectOption("1");
  // S01E05 is free (E01-E04 are imported by now).
  const ep5 = file.getByTestId("episode-select").locator("option", { hasText: /^S01E05/ });
  await file.getByTestId("episode-select").selectOption((await ep5.getAttribute("value")) ?? "");
  await expect(file.getByTestId("episode-chips")).toContainText("S01E05");
  await expect(importButton).toBeEnabled();
  await importButton.click();

  await expect(review).toHaveCount(0, { timeout: 120_000 }); // leaves Needs review once imported
  await expect.poll(episodesWithFile, { timeout: 30_000 }).toContain("1x5");
  const api = await (await import("./helpers")).appApi(baseURL);
  // ferryarr confirms the import through Sonarr's history after the file lands: poll until it's recorded.
  await expect
    .poll(
      async () => {
        const r = await api.get("api/v1/history/packages?filter=imported&q=especial");
        const items = (await r.json()).items as { import_files: { imported_path: string | null }[] }[];
        return items[0]?.import_files?.[0]?.imported_path ?? "";
      },
      { timeout: 60_000 },
    )
    .toContain("/data/tv/Superman (1941)/");
});

test("Replace an existing movie file only after the explicit confirmation", async ({ page }) => {
  const radarr = await arrApi("radarr");
  const movies = radarr ? await (await radarr.get("movie")).json() : [];
  const bbb = movies.find((m: { tmdbId: number }) => m.tmdbId === 10378);
  const before = radarr ? (await (await radarr.get(`moviefile?movieId=${bbb.id}`)).json())[0]?.id : null;

  await openApp(page);
  await navTo(page, "Add");
  await page.getByLabel("Links").fill(`${fakehost}/a/${MOVIE}`);
  await page.getByRole("button", { name: "Check links" }).click();
  await page.getByLabel("Search title").fill("buck bunny");
  await page.getByRole("button", { name: "Search library" }).click();
  const result = page.getByTestId("target-result").filter({ hasText: "Big Buck Bunny" });
  await expect(result).toContainText("Has a file");
  await result.getByRole("button", { name: "Use" }).click();
  await result.getByRole("button", { name: "Use anyway" }).click();
  await expect(page.getByTestId("target-has-file")).toBeVisible();
  await page.getByLabel("Package name").fill("UI Big Buck Bunny again");
  await page.getByRole("button", { name: /Start 1 file/ }).click();

  const pkg = page.getByTestId("package").filter({ hasText: "UI Big Buck Bunny again" });
  await expect(pkg.getByTestId("target-line")).toHaveAttribute("data-import-state", "needs_review", {
    timeout: 120_000,
  });
  await navTo(page, "Needs review");
  const review = page.getByTestId("review-package").filter({ hasText: "UI Big Buck Bunny again" });
  const replace = review.getByTestId("replace-existing");
  await expect(replace).toContainText("Replace the existing file");
  await expect(review.getByRole("button", { name: "Import", exact: true })).toBeDisabled();
  await replace.getByRole("checkbox").check();
  await expect(review.getByRole("button", { name: "Import", exact: true })).toBeEnabled();
  await review.getByRole("button", { name: "Import", exact: true }).click();
  await expect(review).toHaveCount(0, { timeout: 120_000 });

  if (radarr) {
    await expect
      .poll(async () => (await (await radarr.get(`moviefile?movieId=${bbb.id}`)).json())[0]?.id, {
        timeout: 30_000,
      })
      .not.toBe(before);
    const [mf] = await (await radarr.get(`moviefile?movieId=${bbb.id}`)).json();
    expect(mf.languages.map((l: { name: string }) => l.name)).toEqual([LANG]);
  }
});
