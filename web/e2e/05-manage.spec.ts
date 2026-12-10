import { expect, test } from "@playwright/test";
import { navTo, openApp } from "./helpers";

// Hosts, Settings and System, against the e2e stack's real Radarr/Sonarr.
test.describe.configure({ mode: "serial" });
test.beforeEach(({ page: _page }, info) => {
  test.skip(info.project.name !== "desktop", "settings change shared state: once");
});

test("Settings: test the *arr connections, edit downloads and passwords, see env locks", async ({ page }) => {
  await openApp(page);
  await navTo(page, "Settings");
  const radarr = page.getByTestId("connection-radarr");
  // The e2e stack sets the *arr URLs and keys by env: shown locked, key never shown.
  await expect(radarr).toContainText("env");
  await expect(radarr.getByLabel("URL")).toBeDisabled();
  await expect(radarr.getByLabel("API key")).toHaveValue("");
  await radarr.getByRole("button", { name: "Test" }).click();
  await expect(page.getByTestId("test-result-radarr")).toHaveAttribute("data-ok", "true");
  await expect(page.getByTestId("test-result-radarr")).toContainText("Connected, version 6.");
  await page.getByTestId("connection-sonarr").getByRole("button", { name: "Test" }).click();
  await expect(page.getByTestId("test-result-sonarr")).toContainText("Connected, version 4.");
  // Lidarr isn't in the stack.
  await page.getByTestId("connection-lidarr").getByRole("button", { name: "Test" }).click();
  await expect(page.getByTestId("test-result-lidarr")).toHaveAttribute("data-ok", "false");

  // Defaults list the real apps' root folders.
  await expect(page.getByLabel("Radarr root folder")).toContainText("/data/movies");
  await expect(page.getByLabel("Sonarr root folder")).toContainText("/data/tv");

  // Downloads: speed limit round trip, download dir read-only.
  await page.getByLabel("Speed limit").fill("50 MB");
  await page.getByLabel("Speed limit").press("Enter");
  await expect(page.getByTestId("toast").filter({ hasText: "Limited to 50.0 MB/s" })).toBeVisible();
  await page.getByLabel("Speed limit").fill("");
  await page.getByLabel("Speed limit").press("Enter");
  await expect(page.getByTestId("toast").filter({ hasText: "Speed limit off" })).toBeVisible();
  await expect(page.getByTestId("download-dir")).toHaveText("/data/downloads/ferryarr");
  await expect(page.getByLabel("Free space to keep")).toBeDisabled(); // FERRYARR_DISK_MARGIN_BYTES locks it

  // Passwords: add one, it shows masked, remove it.
  const pw = `ui-${Date.now()}`;
  await page.getByLabel("New archive password").fill(pw);
  await page.getByRole("button", { name: "Add", exact: true }).click();
  const list = page.getByTestId("password-list");
  await expect(list).not.toContainText(pw);
  await page.getByRole("button", { name: "Show" }).click();
  await expect(list).toContainText(pw);
  const row = list.locator("li").filter({ hasText: pw });
  await row.getByRole("button", { name: /Remove password/ }).click();
  await expect(list).not.toContainText(pw);

  await expect(page.getByTestId("auth-mode")).toContainText("None");
});

test("Hosts: capabilities, health counters, concurrency and write-only credentials", async ({ page }) => {
  await openApp(page);
  await navTo(page, "Hosts");
  const http = page.getByTestId("host-card").filter({ has: page.getByRole("heading", { name: "HTTP(S)" }) });
  await expect(http.getByTestId("host-health")).toContainText("succeeded");
  const mega = page.locator('[data-testid="host-card"][data-host="mega"]');
  await expect(mega).toContainText("Folders");
  await mega.getByLabel("Downloads at once").fill("2");
  await mega.getByRole("button", { name: "Save", exact: true }).click();
  await expect(mega).toContainText("Now 2");
  await mega.getByLabel("Downloads at once").fill("");
  await mega.getByRole("button", { name: "Save", exact: true }).click();
  await expect(mega).toContainText("Now 1");

  // Credentials: saved, never shown again, then removed.
  const email = `ui-${Date.now()}@example.org`;
  await mega.getByLabel("Email").fill(email);
  await mega.getByLabel("Password").fill(`pw-${Date.now()}`);
  await mega.getByRole("button", { name: "Save account" }).click();
  await expect(mega.getByTestId("host-credentials-state")).toContainText("Saved: email, password");
  await expect(mega.getByLabel("Password")).toHaveValue("");
  const hosts = await (await page.request.get("api/v1/hosts")).text();
  expect(hosts).not.toContain(email);
  await mega.getByRole("button", { name: "Remove account" }).click();
  await expect(mega.getByTestId("host-credentials-state")).toContainText("Not set");
});

test("System: versions, tools, disk, DB size, logs and the API docs link", async ({ page }) => {
  await openApp(page);
  await navTo(page, "System");
  await expect(page.getByTestId("system-commit")).not.toBeEmpty();
  if (process.env.EXPECT_COMMIT)
    await expect(page.getByTestId("system-commit")).toHaveText(process.env.EXPECT_COMMIT);
  await expect(page.getByTestId("db-size")).not.toHaveText("?");
  await expect(page.getByTestId("disk-free")).toContainText("B");
  await expect(page.getByText("Connected, version 6.").first()).toBeVisible();
  await expect(page.getByTestId("logs").locator("div").first()).toBeVisible(); // at least one line
  const docs = page.getByRole("link", { name: /API docs/ });
  const res = await page.request.get((await docs.getAttribute("href")) ?? "");
  expect(res.status()).toBe(200);
});
