import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { initials } from "../components/Poster";
import { wavePath } from "../components/TideGauge";
import { ToastProvider } from "../components/Toasts";
import { ErrorBoundary } from "../components/ui";
import { parseRate, when } from "../lib/format";
import { routeFromPath } from "../lib/router";
import { backoffDelay, liveSpeed } from "../lib/store";
import type { HostView, PackageView, SettingsView } from "../lib/types";
import { mockRoutes } from "../test/fetch";
import { folderTree } from "./Add";
import { HistoryPage, outcome } from "./History";
import { HostsPage, health } from "./Hosts";
import { moveTo, QueuePage } from "./Queue";
import { bookmarkletCode, SettingsPage } from "./Settings";
import { SystemPage } from "./System";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const pkg = (over: Partial<PackageView>): PackageView => ({
  id: 1,
  name: "P",
  dir: "1-p",
  priority: 1,
  paused: false,
  status: "downloading",
  error: null,
  size: 100,
  bytes_done: 50,
  speed: 0,
  eta: null,
  counts: {},
  links: [],
  files: [],
  created_at: "2026-12-01T10:00:00+00:00",
  finished_at: null,
  ...over,
});

describe("helpers", () => {
  it("moves a package to a new place in the order", () => {
    expect(moveTo([1, 2, 3, 4], 4, 0)).toEqual([4, 1, 2, 3]);
    expect(moveTo([1, 2, 3, 4], 1, 2)).toEqual([2, 3, 1, 4]);
    expect(moveTo([1, 2, 3], 2, 99)).toEqual([1, 3, 2]);
    expect(moveTo([1, 2, 3], 3, -5)).toEqual([3, 1, 2]);
  });

  it("groups resolved files into a folder tree, root files first", () => {
    const f = (name: string, rel_path: string) => ({
      key: `${rel_path}/${name}`,
      name,
      rel_path,
      size: 1,
      host: "h",
      online: true,
      error: null,
      supports_range: true,
    });
    const tree = folderTree([f("b", "S01/Extras"), f("a", ""), f("c", "S01"), f("d", "S01")]);
    expect(tree.map((g) => [g.folder, g.depth, g.files.length])).toEqual([
      ["", 0, 1],
      ["S01", 1, 2],
      ["S01/Extras", 2, 1],
    ]);
  });

  it("backs off reconnects exponentially up to 30 s", () => {
    expect([0, 1, 2, 3, 4, 5, 10].map(backoffDelay)).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000]);
  });

  it("sums the live speed of files downloading", () => {
    const file = { selected: true, speed: 100, state: "downloading" } as PackageView["files"][number];
    const paused = { ...file, state: "paused" } as PackageView["files"][number];
    expect(liveSpeed([pkg({ files: [file, file, paused] })])).toBe(200);
  });

  it("parses speed limits, formats dates, routes and initials", () => {
    expect(parseRate("2.5 MB")).toBe(2_500_000);
    expect(parseRate("800kb/s")).toBe(800_000);
    expect(parseRate("3")).toBe(3_000_000);
    expect(parseRate("")).toBe(0);
    expect(parseRate("fast")).toBeNull();
    expect(when("2026-03-04T10:05:00Z", new Date("2026-06-01"))).toMatch(/Mar|3/);
    expect(when(null)).toBe("");
    expect(routeFromPath("/ferry/history", "/ferry/")).toBe("history");
    expect(routeFromPath("/settings", "/")).toBe("settings");
    expect(routeFromPath("/nope", "/")).toBe("queue");
    expect(initials("Big Buck Bunny (2008)")).toBe("BB");
    expect(initials("")).toBe("?");
  });

  it("draws the tide gauge wave inside its box", () => {
    const d = wavePath([0, 5, 10, 5], 100, 40);
    expect(d.startsWith("M0 38.0")).toBe(true);
    expect(d.endsWith("L100 40 L0 40 Z")).toBe(true);
    expect(wavePath([], 10, 10)).toBe("M0 10H10V10Z");
  });

  it("names history outcomes and host health", () => {
    expect(outcome({ status: "done", import_state: "imported" })).toBe("imported");
    expect(outcome({ status: "done", import_state: "failed" })).toBe("failed");
    expect(outcome({ status: "failed", import_state: "none" })).toBe("failed");
    expect(outcome({ status: "done", import_state: "none" })).toBe("done");
    expect(health({ success: 3, failure: 1, last_error: null, last_at: null })).toBe(75);
    expect(health({ success: 0, failure: 0, last_error: null, last_at: null })).toBeNull();
  });
});

describe("Queue page", () => {
  const queue = (packages: PackageView[], loaded = true) => ({
    packages,
    queue: { paused: false, reason: null, running: 1, max_concurrent: 3, speed_limit: 0, speed: 0 },
    connected: true,
    loaded,
    reload: async () => {},
  });

  it("shows skeletons while loading, then an empty state", () => {
    const { rerender } = render(
      <ToastProvider>
        <QueuePage queue={queue([], false)} onAdd={() => {}} />
      </ToastProvider>,
    );
    expect(screen.getByTestId("skeleton")).toBeInTheDocument();
    rerender(
      <ToastProvider>
        <QueuePage queue={queue([])} onAdd={() => {}} />
      </ToastProvider>,
    );
    expect(screen.getByTestId("queue-empty")).toHaveTextContent("Nothing in the queue");
  });

  it("shows the target poster and reorders with the priority menu and the keyboard", async () => {
    const calls = mockRoutes({ "POST http://localhost:3000/api/v1/packages/reorder": () => ({ items: [] }) });
    const user = userEvent.setup();
    const packages = [
      pkg({ id: 1, name: "One" }),
      pkg({
        id: 2,
        name: "Two",
        priority: 2,
        target: { app: "radarr", id: 5, title: "Big Buck Bunny (2008)", poster: "https://img/p.jpg" },
      }),
      pkg({ id: 3, name: "Three", priority: 3 }),
    ];
    render(
      <ToastProvider>
        <QueuePage queue={queue(packages)} onAdd={() => {}} />
      </ToastProvider>,
    );
    const rows = screen.getAllByTestId("package");
    expect(within(rows[1] as HTMLElement).getByTestId("poster")).toHaveAttribute("src", "https://img/p.jpg");
    expect(within(rows[1] as HTMLElement).getByTestId("target-title")).toHaveTextContent("Big Buck Bunny");

    await user.selectOptions(within(rows[2] as HTMLElement).getByTestId("priority"), "top");
    await waitFor(() => expect(calls.at(-1)?.body).toEqual({ ids: [3, 1, 2] }));

    fireEvent.keyDown(within(rows[0] as HTMLElement).getByTestId("drag-handle"), { key: "ArrowDown" });
    await waitFor(() => expect(calls.at(-1)?.body).toEqual({ ids: [2, 1, 3] }));
  });

  it("reorders by drag and drop", async () => {
    const calls = mockRoutes({ "POST http://localhost:3000/api/v1/packages/reorder": () => ({ items: [] }) });
    render(
      <ToastProvider>
        <QueuePage
          queue={queue([
            pkg({ id: 1, name: "One" }),
            pkg({ id: 2, name: "Two" }),
            pkg({ id: 3, name: "Three" }),
          ])}
          onAdd={() => {}}
        />
      </ToastProvider>,
    );
    const rows = screen.getAllByTestId("package") as HTMLElement[];
    const dataTransfer = { setData: () => {}, effectAllowed: "" };
    fireEvent.mouseDown(within(rows[2] as HTMLElement).getByTestId("drag-handle"));
    fireEvent.dragStart(rows[2] as HTMLElement, { dataTransfer });
    fireEvent.dragOver(rows[0] as HTMLElement, { dataTransfer, clientY: -100 });
    fireEvent.drop(rows[0] as HTMLElement, { dataTransfer });
    await waitFor(() => expect(calls.at(-1)?.body).toEqual({ ids: [3, 1, 2] }));
  });

  it("asks before removing, with or without the files", async () => {
    const calls = mockRoutes({});
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <QueuePage queue={queue([pkg({ id: 4, name: "Four" })])} onAdd={() => {}} />
      </ToastProvider>,
    );
    await user.click(screen.getByRole("button", { name: "Remove" }));
    await user.click(screen.getByRole("button", { name: "Remove and delete files" }));
    await waitFor(() =>
      expect(
        calls.some((c) => c.method === "DELETE" && c.url.endsWith("/packages/4?delete_files=true")),
      ).toBe(true),
    );
  });
});

describe("History page", () => {
  it("filters and searches finished packages and shows where files went", async () => {
    const item = {
      ...pkg({ id: 7, name: "Big Buck Bunny (Latino)", status: "done" }),
      import_state: "imported" as const,
      target: { app: "radarr" as const, id: 5, title: "Big Buck Bunny (2008)", poster: null },
      file_count: 1,
      imported_at: "2026-12-01T10:05:00+00:00",
      import_files: [
        {
          path: "Big.Buck.Bunny.mkv",
          state: "imported",
          imported_path: "/data/movies/Big Buck Bunny (2008)/Big Buck Bunny.mkv",
          error: null,
        },
      ],
    };
    const calls = mockRoutes({
      "GET http://localhost:3000/api/v1/history/packages": (_b, url) => ({
        items: url.includes("filter=failed") ? [] : [item],
        counts: { all: 1, imported: 1, downloaded: 0, failed: 0 },
      }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <HistoryPage />
      </ToastProvider>,
    );
    const row = await screen.findByTestId("history-item");
    expect(row).toHaveAttribute("data-outcome", "imported");
    expect(row).toHaveTextContent("Big Buck Bunny (2008) in Radarr");
    await user.click(within(row).getByRole("button", { name: "Big Buck Bunny (Latino)" }));
    expect(screen.getByTestId("history-detail")).toHaveTextContent("/data/movies/Big Buck Bunny (2008)");

    await user.click(screen.getByTestId("history-filter-failed"));
    expect(await screen.findByTestId("history-empty")).toHaveTextContent("Nothing matches");
    await user.type(screen.getByLabelText("Search history"), "bunny");
    await waitFor(() => expect(calls.some((c) => c.url.includes("filter=failed&q=bunny"))).toBe(true));
  });
});

const host = (over: Partial<HostView> = {}): HostView => ({
  name: "mega",
  label: "MEGA",
  domains: ["mega.nz"],
  capabilities: { folders: true, resume: false, needs_account: false, account: true, captcha: false },
  credential_fields: ["email", "password"],
  default_concurrency: 1,
  stats: { success: 9, failure: 1, last_error: "quota exceeded", last_at: null },
  enabled: true,
  concurrency: null,
  has_credentials: false,
  credential_fields_set: [],
  effective_concurrency: 1,
  ...over,
});

describe("Hosts page", () => {
  it("shows capabilities and health, sets concurrency and writes credentials without reading them back", async () => {
    const calls = mockRoutes({
      "GET http://localhost:3000/api/v1/hosts": () => ({ items: [host()] }),
      "PATCH http://localhost:3000/api/v1/hosts/mega": (body) =>
        host({
          concurrency: (body as { concurrency?: number }).concurrency ?? null,
          has_credentials: Boolean((body as { credentials?: object }).credentials),
          credential_fields_set: (body as { credentials?: object }).credentials ? ["email", "password"] : [],
        }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <HostsPage />
      </ToastProvider>,
    );
    const card = await screen.findByTestId("host-card");
    expect(card).toHaveTextContent("Folders");
    expect(within(card).getByTestId("host-health")).toHaveTextContent("90%");
    expect(card).toHaveTextContent("quota exceeded");

    await user.type(within(card).getByLabelText("Downloads at once"), "2");
    await user.click(within(card).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ concurrency: 2 }));

    const pw = `pw-${crypto.randomUUID()}`;
    await user.type(within(card).getByLabelText("Email"), "someone@example.org");
    await user.type(within(card).getByLabelText("Password"), pw);
    expect(within(card).getByLabelText("Password")).toHaveAttribute("type", "password");
    await user.click(within(card).getByRole("button", { name: "Save account" }));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "PATCH").at(-1)?.body).toEqual({
        credentials: { email: "someone@example.org", password: pw },
      }),
    );
    await waitFor(() => expect(within(card).getByLabelText("Password")).toHaveValue(""));
    expect(within(card).getByTestId("host-credentials-state")).toHaveTextContent("Saved: email, password");
  });
});

const setting = <T,>(value: T, locked = false) => ({ value, locked });
const settingsView = (over: Partial<SettingsView> = {}): SettingsView => ({
  max_concurrent: setting(3),
  max_per_host: setting(2),
  per_host_limits: setting({}),
  speed_limit: setting(0),
  max_attempts: setting(5),
  disk_margin_bytes: setting(5 * 1024 ** 3),
  default_language: setting("Spanish (Latino)"),
  default_root_folder: setting(""),
  default_quality_profile: setting(""),
  default_root_folders: setting({}),
  default_quality_profiles: setting({}),
  archive_passwords: setting({ count: 1 }),
  delete_archives: setting(true),
  auto_import: setting(true),
  cleanup_after_import: setting(true),
  radarr_url: setting("http://radarr:7878", true),
  radarr_api_key: setting({ set: true }, true),
  sonarr_url: setting(""),
  sonarr_api_key: setting({ set: false }),
  lidarr_url: setting(""),
  lidarr_api_key: setting({ set: false }),
  ...over,
});

describe("Settings page", () => {
  it("tests and saves connections, shows env locks, edits downloads and passwords", async () => {
    let current = settingsView();
    const calls = mockRoutes({
      "GET http://localhost:3000/api/v1/settings/server": () => ({
        auth: "none",
        api_key_set: false,
        url_base: "",
        download_dir: "/data/downloads/ferryarr",
        log_level: "info",
        config_dir: "/config",
      }),
      "GET http://localhost:3000/api/v1/settings/archive_passwords": () => ({ items: ["first-pw"] }),
      "GET http://localhost:3000/api/v1/settings": () => current,
      "PATCH http://localhost:3000/api/v1/settings": (body) => {
        const b = body as Record<string, unknown>;
        current = settingsView({
          ...(b.speed_limit !== undefined ? { speed_limit: setting(b.speed_limit as number) } : {}),
          ...(b.archive_passwords
            ? { archive_passwords: setting({ count: (b.archive_passwords as string[]).length }) }
            : {}),
        });
        return current;
      },
      "POST http://localhost:3000/api/v1/arr/sonarr/test": () => ({
        ok: true,
        version: "4.0.20",
        error: null,
      }),
      "GET http://localhost:3000/api/v1/targets": () => new Response("{}", { status: 409 }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <SettingsPage />
      </ToastProvider>,
    );
    const radarr = await screen.findByTestId("connection-radarr");
    expect(radarr).toHaveTextContent("env");
    expect(within(radarr).getByLabelText("URL")).toBeDisabled();
    expect(within(radarr).getByLabelText("API key")).toHaveAttribute("placeholder", "saved, type to replace");

    const sonarr = screen.getByTestId("connection-sonarr");
    const key = `k${crypto.randomUUID().replace(/-/g, "")}`;
    await user.type(within(sonarr).getByLabelText("URL"), "http://sonarr:8989");
    await user.type(within(sonarr).getByLabelText("API key"), key);
    await user.click(within(sonarr).getByRole("button", { name: "Test" }));
    expect(await within(sonarr).findByTestId("test-result-sonarr")).toHaveTextContent(
      "Connected, version 4.0.20",
    );
    expect(calls.find((c) => c.url.endsWith("/arr/sonarr/test"))?.body).toEqual({
      url: "http://sonarr:8989",
      api_key: key,
    });
    await user.click(within(sonarr).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({
        sonarr_url: "http://sonarr:8989",
        sonarr_api_key: key,
      }),
    );

    expect(screen.getByTestId("download-dir")).toHaveTextContent("/data/downloads/ferryarr");
    await user.type(screen.getByLabelText("Speed limit"), "2.5 MB");
    await user.click(
      within(screen.getByLabelText("Speed limit").closest("form") as HTMLElement).getByRole("button"),
    );
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "PATCH").at(-1)?.body).toEqual({ speed_limit: 2_500_000 }),
    );

    expect(await screen.findByTestId("password-list")).toHaveTextContent("•");
    await user.type(screen.getByLabelText("New archive password"), "second-pw");
    await user.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "PATCH").at(-1)?.body).toEqual({
        archive_passwords: ["first-pw", "second-pw"],
      }),
    );
    expect(screen.getByTestId("auth-mode")).toHaveTextContent("None");
  });

  it("shows and regenerates the API key, builds the bookmarklet, lists backups", async () => {
    const first = crypto.randomUUID().replace(/-/g, "");
    const second = crypto.randomUUID().replace(/-/g, "");
    const calls = mockRoutes({
      "GET http://localhost:3000/api/v1/settings/server": () => ({
        auth: "form",
        auth_username: "admin",
        api_key_set: true,
        api_key_locked: false,
        url_base: "",
        download_dir: "/data/downloads/ferryarr",
        log_level: "info",
        config_dir: "/config",
        notifications: { configured: true, on: ["finished", "needs_review"], quota_seconds: 3600 },
        backups: { dir: "/config/backups", keep: 7 },
      }),
      "GET http://localhost:3000/api/v1/settings/api_key": () => ({ api_key: first, locked: false }),
      "POST http://localhost:3000/api/v1/settings/api_key/regenerate": () => ({
        api_key: second,
        locked: false,
      }),
      "GET http://localhost:3000/api/v1/settings/archive_passwords": () => ({ items: [] }),
      "GET http://localhost:3000/api/v1/settings": () => settingsView(),
      "GET http://localhost:3000/api/v1/system/backups": () => ({
        dir: "/config/backups",
        keep: 7,
        items: [{ name: "ferryarr-2026-12-10.db", date: "2026-12-10", size: 4096 }],
      }),
      "POST http://localhost:3000/api/v1/notifications/test": () => ({ ok: true, error: null }),
      "GET http://localhost:3000/api/v1/targets": () => new Response("{}", { status: 409 }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <SettingsPage />
      </ToastProvider>,
    );
    const key = await screen.findByTestId("api-key");
    await waitFor(() => expect(key).toHaveTextContent("•".repeat(32)));
    expect(screen.getByTestId("auth-mode")).toHaveTextContent("Form: a login page");
    expect(screen.getByTestId("auth-mode")).toHaveTextContent("Signed in as admin");
    expect(screen.getByRole("link", { name: "Sign out" })).toHaveAttribute(
      "href",
      "http://localhost:3000/logout",
    );
    const authPanel = screen.getByRole("region", { name: "Security" });
    await user.click(within(authPanel).getByRole("button", { name: "Show" }));
    expect(key).toHaveTextContent(first);

    // The bookmarklet opens this ferryarr's Add page with the tab's URL; the key only when asked.
    const link = screen.getByTestId("bookmarklet");
    await waitFor(() => expect(link.getAttribute("href")).toBe(bookmarkletCode("http://localhost:3000/add")));
    expect(link.getAttribute("href")).not.toContain(first);
    await user.click(screen.getByRole("switch", { name: "Include the API key" }));
    await waitFor(() => expect(link.getAttribute("href")).toContain(`apikey=${first}`));
    expect(screen.getByTestId("add-url")).toHaveTextContent("http://localhost:3000/add?links=");

    await user.click(within(authPanel).getByRole("button", { name: "Regenerate" }));
    await user.click(within(authPanel).getByRole("button", { name: "Yes, regenerate" }));
    await waitFor(() => expect(key).toHaveTextContent(second));
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api_key/regenerate"))).toBe(true);
    await waitFor(() => expect(link.getAttribute("href")).toContain(`apikey=${second}`));

    expect(screen.getByTestId("notify-status")).toHaveTextContent("On: finished, needs review");
    await user.click(screen.getByRole("button", { name: "Send a test" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/notifications/test"))).toBe(true));
    expect(await screen.findByTestId("backup-list")).toHaveTextContent("ferryarr-2026-12-10.db");
  });

  it("bookmarklet code opens the Add page with the encoded URL", () => {
    const code = bookmarkletCode("https://ferryarr.example/add");
    expect(code.startsWith("javascript:")).toBe(true);
    const opened: string[] = [];
    const fn = new Function("window", "location", "encodeURIComponent", code.slice("javascript:".length));
    fn({ open: (u: string) => opened.push(u) }, { href: "https://mega.nz/file/a#b c" }, encodeURIComponent);
    expect(opened).toEqual(["https://ferryarr.example/add?links=https%3A%2F%2Fmega.nz%2Ffile%2Fa%23b%20c"]);
  });
});

describe("System page", () => {
  it("shows versions, tools, disk, DB size, the API docs link and recent logs", async () => {
    mockRoutes({
      "GET http://localhost:3000/api/system": () => ({
        version: "0.4.0",
        commit: "abc123",
        build_date: "2026-12-01",
        python: "3.13.5",
        tools: { megadl: "1.11", "7z": null },
        arr: { radarr: { configured: true, reachable: true, version: "6.4" } },
        download_dir: { path: "/data/downloads/ferryarr", free_bytes: 5_000_000_000 },
        db: { path: "/config/ferryarr.db", size_bytes: 123_000 },
      }),
      "GET http://localhost:3000/api/v1/system/logs": () => ({
        items: [
          { ts: "2026-12-01T10:00:01+00:00", level: "INFO", logger: "ferryarr.engine", message: "started" },
        ],
      }),
    });
    render(<SystemPage />);
    expect(await screen.findByTestId("system-commit")).toHaveTextContent("abc123");
    expect(screen.getByTestId("db-size")).toHaveTextContent("123 KB");
    expect(screen.getByTestId("disk-free")).toHaveTextContent("5.00 GB");
    expect(screen.getByText("not installed")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /API docs/ })).toHaveAttribute(
      "href",
      "http://localhost:3000/api/docs",
    );
    expect(await screen.findByTestId("logs")).toHaveTextContent("engine: started");
  });
});

function Boom(): never {
  throw new Error("kaboom");
}

describe("Error boundary", () => {
  it("shows the error instead of a blank page", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );
    expect(screen.getByTestId("error-boundary")).toHaveTextContent("kaboom");
    spy.mockRestore();
  });
});
