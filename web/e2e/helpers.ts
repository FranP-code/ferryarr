import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import AxeBuilder from "@axe-core/playwright";
import { type APIRequestContext, expect, type Page, request } from "@playwright/test";

export const fakehost = process.env.FAKEHOST_URL ?? "http://fakehost:8080";
const here = dirname(fileURLToPath(import.meta.url));
/** Where the page screenshots go (committed under docs/screenshots by the maintainer's run). */
export const screenshotsDir = process.env.SCREENSHOTS_DIR || resolve(here, "../../docs/screenshots");

/** Wait for the app shell and its live SSE connection. */
export async function openApp(page: Page, path = "./") {
  await page.goto(path);
  await expect(page.getByTestId("shell")).toHaveAttribute("data-live", "true");
}

/** Navigate with the sidebar (desktop) or the menu drawer (phone). */
export async function navTo(page: Page, name: string) {
  const menu = page.getByRole("button", { name: "Menu" });
  if (await menu.isVisible()) {
    if ((await menu.getAttribute("aria-expanded")) !== "true") await menu.click();
    await page
      .getByRole("navigation", { name: "Menu" })
      .getByRole("link", { name: new RegExp(`^${name}( \\d+)?$`) })
      .click();
  } else {
    await page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: new RegExp(`^${name}( \\d+)?$`) })
      .click();
  }
}

/** No serious or critical axe-core violations on the current page. */
export async function expectAccessible(page: Page, what: string) {
  // Settle colour transitions first: axe must judge the final colours, not a frame mid-fade.
  await page.addStyleTag({
    content: "*, *::before, *::after { transition: none !important; animation: none !important; }",
  });
  const r = await new AxeBuilder({ page }).analyze();
  const bad = r.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(
    bad.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`),
    `axe violations on ${what}`,
  ).toEqual([]);
}

export async function expectNoHorizontalOverflow(page: Page, what: string) {
  const { scroll, inner } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    inner: window.innerWidth,
  }));
  expect(scroll, `${what} overflows horizontally`).toBeLessThanOrEqual(inner);
}

export async function screenshot(page: Page, name: string) {
  mkdirSync(screenshotsDir, { recursive: true });
  // Posters are lazy: load them all (a full-page shot doesn't scroll), then wait until each has settled.
  await page.evaluate(async () => {
    const imgs = [...document.images];
    for (const img of imgs) img.loading = "eager";
    await Promise.all(
      imgs.map((img) =>
        img.complete
          ? null
          : new Promise((done) => {
              img.addEventListener("load", done, { once: true });
              img.addEventListener("error", done, { once: true });
              setTimeout(done, 5000);
            }),
      ),
    );
  });
  await page.screenshot({
    path: resolve(screenshotsDir, `${name}.png`),
    fullPage: true,
    animations: "disabled",
  });
}

/** A client for a real *arr app in the e2e stack (null when the env doesn't point at one). */
export async function arrApi(app: "radarr" | "sonarr"): Promise<APIRequestContext | null> {
  const base = process.env[`${app.toUpperCase()}_PUBLIC`];
  const key = process.env[`E2E_${app.toUpperCase()}_API_KEY`];
  if (!base || !key) return null;
  return request.newContext({
    baseURL: `${base.replace(/\/$/, "")}/api/v3/`,
    extraHTTPHeaders: { "X-Api-Key": key },
  });
}

/** ferryarr's own API, on the same origin as the page. */
export async function appApi(baseURL: string | undefined): Promise<APIRequestContext> {
  return request.newContext({ baseURL });
}

/** Stop and remove every package still downloading or queued (keeps finished ones for History), so a spec
 * isn't starved by leftovers of an earlier one. */
export async function clearActive(page: Page) {
  const r = await page.request.get("api/v1/packages");
  const { items } = (await r.json()) as { items: { id: number; status: string }[] };
  for (const p of items) {
    if (p.status !== "done" && p.status !== "failed") {
      await page.request.delete(`api/v1/packages/${p.id}?delete_files=true`);
    }
  }
}
