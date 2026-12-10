import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toasts";
import { AddPage } from "./Add";

const resolved = {
  urls: ["http://h/a.mkv", "http://h/b.txt", "http://h/gone"],
  links: [
    {
      url: "http://h/a.mkv",
      plugin: "http",
      online: true,
      error: null,
      files: [
        {
          key: "a.mkv",
          name: "a.mkv",
          rel_path: "",
          size: 2000,
          host: "h",
          online: true,
          error: null,
          supports_range: true,
        },
      ],
    },
    {
      url: "http://h/b.txt",
      plugin: "http",
      online: true,
      error: null,
      files: [
        {
          key: "b.txt",
          name: "b.txt",
          rel_path: "",
          size: 10,
          host: "h",
          online: true,
          error: null,
          supports_range: true,
        },
      ],
    },
    { url: "http://h/gone", plugin: "http", online: false, error: "offline: HTTP 404", files: [] },
  ],
  total_size: 2010,
};

const hostsResolved = {
  urls: ["https://www.mediafire.com/folder/abc12345", "https://mega.nz/file/x#k", "https://1fichier.com/?zz"],
  links: [
    {
      url: "https://www.mediafire.com/folder/abc12345",
      plugin: "mediafire",
      host_label: "MediaFire",
      folder: true,
      online: true,
      error: null,
      error_kind: null,
      files: [
        {
          key: "a.part1.rar",
          name: "a.part1.rar",
          rel_path: "",
          size: 100,
          host: "mediafire:folder",
          online: true,
          error: null,
          supports_range: true,
        },
        {
          key: "Sub/a.part2.rar",
          name: "a.part2.rar",
          rel_path: "Sub",
          size: 100,
          host: "mediafire:folder",
          online: true,
          error: null,
          supports_range: true,
        },
        {
          key: "gone.bin",
          name: "gone.bin",
          rel_path: "",
          size: 5,
          host: "mediafire:folder",
          online: false,
          error: "password-protected file",
          supports_range: true,
        },
      ],
    },
    {
      url: "https://mega.nz/file/x#k",
      plugin: "mega",
      host_label: "MEGA",
      folder: false,
      online: false,
      error: "quota exceeded: over quota",
      error_kind: "quota",
      files: [],
    },
    {
      url: "https://1fichier.com/?zz",
      plugin: "1fichier",
      host_label: "1fichier",
      folder: false,
      online: false,
      error: "unsupported: captcha (recaptcha on the page)",
      error_kind: "captcha",
      files: [],
    },
  ],
  total_size: 200,
  counts: { links: 3, files: 3, online: 2, offline: 1, failed_links: 2 },
};

function mockFetch(data: unknown = resolved) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, body });
      const json = url.endsWith("linkgrabber/resolve") ? data : { id: 7 };
      return new Response(JSON.stringify(json), { status: url.endsWith("packages") ? 201 : 200 });
    }),
  );
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Add page", () => {
  it("resolves pasted text, lets you untick files and starts a package", async () => {
    const calls = mockFetch();
    const onStarted = vi.fn();
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <AddPage onStarted={onStarted} />
      </ToastProvider>,
    );
    await user.type(screen.getByLabelText("Links"), "see http://h/a.mkv");
    await user.click(screen.getByRole("button", { name: "Check links" }));

    const files = await screen.findAllByTestId("resolved-file");
    expect(files).toHaveLength(2);
    expect(screen.getByText("offline: HTTP 404")).toBeInTheDocument();
    expect(screen.getByLabelText("Package name")).toHaveValue("a");

    await user.click(screen.getByRole("checkbox", { name: /b\.txt/ }));
    await user.click(screen.getByRole("button", { name: /Start 1 file/ }));

    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    const create = calls.find((c) => c.url.endsWith("api/v1/packages"));
    expect(create?.body).toEqual({ name: "a", links: ["http://h/a.mkv"], excluded: {} });
  });

  it("groups files per host link, shows folders, offline files and per-host errors, sends passwords", async () => {
    const calls = mockFetch(hostsResolved);
    const onStarted = vi.fn();
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <AddPage onStarted={onStarted} />
      </ToastProvider>,
    );
    await user.type(screen.getByLabelText("Links"), "links");
    await user.click(screen.getByRole("button", { name: "Check links" }));

    const links = await screen.findAllByTestId("resolved-link");
    expect(links).toHaveLength(3);
    expect(links[0]).toHaveAttribute("data-plugin", "mediafire");
    expect(within(links[0] as HTMLElement).getByText("MediaFire")).toBeInTheDocument();
    expect(screen.getByTestId("folder-info")).toHaveTextContent("Folder · 3 files");
    expect(screen.getByText("Sub/")).toBeInTheDocument();
    expect(screen.getByTestId("resolve-summary")).toHaveTextContent(
      "2 files online, 1 offline, 2 links failed",
    );

    const offline = screen.getByRole("checkbox", { name: /gone\.bin/ });
    expect(offline).toBeDisabled();
    expect(offline).not.toBeChecked();
    expect(screen.getByText("password-protected file")).toBeInTheDocument();

    const errors = screen.getAllByTestId("resolved-link-error");
    expect(errors.map((e) => e.getAttribute("data-error-kind"))).toEqual(["quota", "captcha"]);
    expect(screen.getByText("Quota exceeded, try later")).toBeInTheDocument();
    expect(screen.getByText("Needs a captcha (unsupported)")).toBeInTheDocument();

    // "All" toggles every online file of the folder.
    const all = within(links[0] as HTMLElement).getByRole("checkbox", { name: "All" });
    expect(all).toBeChecked();
    await user.click(all);
    expect(screen.getByRole("button", { name: /Start 0 files/ })).toBeDisabled();
    await user.click(all);

    const [first, second] = [crypto.randomUUID(), crypto.randomUUID()];
    await user.type(screen.getByLabelText("Archive passwords"), `${first}{enter}  {enter}${second}`);
    await user.click(screen.getByRole("button", { name: /Start 2 files/ }));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    const create = calls.find((c) => c.url.endsWith("api/v1/packages"));
    expect(create?.body).toEqual({
      name: "a.part1",
      links: ["https://www.mediafire.com/folder/abc12345"],
      excluded: { "https://www.mediafire.com/folder/abc12345": ["gone.bin"] },
      options: { passwords: [first, second] },
    });
  });
});
