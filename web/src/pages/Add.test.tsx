import { render, screen, waitFor } from "@testing-library/react";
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

function mockFetch() {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, body });
      const json = url.endsWith("linkgrabber/resolve") ? resolved : { id: 7 };
      return new Response(JSON.stringify(json), { status: url.endsWith("packages") ? 201 : 200 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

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
});
