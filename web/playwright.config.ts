import { defineConfig, devices } from "@playwright/test";

// Runs against an already running ferryarr (the CI e2e compose stack, or a local server).
// FERRYARR_E2E_URL: the app URL. FAKEHOST_URL: the fake file host as ferryarr reaches it.
export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 30_000 },
  // One worker: the specs share one ferryarr and run in file order (01-smoke … 05-manage).
  workers: 1,
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.FERRYARR_E2E_URL ?? "http://127.0.0.1:8484",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 } } },
    { name: "mobile", use: { ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 } } },
  ],
});
