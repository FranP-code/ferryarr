import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TargetPicker } from "../components/TargetPicker";
import { ToastProvider } from "../components/Toasts";
import type { PackageView, ReviewPayload } from "../lib/types";
import { TargetLine } from "./Queue";
import { ReviewPage } from "./Review";

const pkg = (over: Partial<PackageView>): PackageView => ({
  id: 3,
  name: "Superman extra",
  dir: "3-superman-extra",
  priority: 1,
  paused: false,
  status: "done",
  error: null,
  size: 0,
  bytes_done: 0,
  speed: 0,
  eta: null,
  counts: {},
  links: [],
  files: [],
  created_at: "",
  finished_at: null,
  ...over,
});

const episodes = [
  { id: 6, season: 1, episode: 1, absolute: 1, title: "The Mad Scientist", has_file: true },
  { id: 8, season: 1, episode: 3, absolute: 3, title: "Billion Dollar Limited", has_file: false },
];

const baseFile: ReviewPayload["files"][number] = {
  path: "/data/downloads/ferryarr/3-superman-extra/Superman.Corto.Latino.mkv",
  relative_path: "Superman.Corto.Latino.mkv",
  size: 134654,
  quality_name: "HDTV-720p",
  languages: [{ id: 34, name: "Spanish (Latino)" }],
  parsed_languages: ["Spanish (Latino)"],
  rejections: ["Unknown Series"],
  excluded: false,
  exclude_reason: null,
  manual: false,
  state: "pending",
  episodes: [],
  episode_source: null,
};
const ep3 = { id: 8, season: 1, episode: 3, absolute: 3, title: "Billion Dollar Limited", has_file: false };

const review = (over: Partial<ReviewPayload> = {}): ReviewPayload => ({
  package_id: 3,
  name: "Superman extra",
  import_state: "needs_review",
  target: { app: "sonarr", id: 1, title: "Superman (1941)" },
  language: { id: 34, name: "Spanish (Latino)" },
  existing_file: null,
  replace_existing: false,
  needs_replace_confirmation: false,
  files: [baseFile],
  series_episodes: episodes,
  problems: ["Superman.Corto.Latino.mkv: no episode match"],
  command: null,
  error: null,
  ...over,
});

function mockFetch(routes: Record<string, (body: unknown) => unknown>) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      const method = init?.method ?? "GET";
      calls.push({ method, url, body });
      const key = Object.keys(routes).find((k) => `${method} ${url}`.includes(k));
      const json = key ? routes[key]?.(body) : {};
      if (json instanceof Response) return json;
      return new Response(JSON.stringify(json), { status: 200 });
    }),
  );
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Needs review page", () => {
  it("shows each file's match and warnings, sets an episode, then imports", async () => {
    let current = review();
    const calls = mockFetch({
      "GET http://localhost:3000/api/v1/packages/3/review": () => current,
      "PATCH http://localhost:3000/api/v1/packages/3/review": () => {
        current = review({
          files: [{ ...baseFile, episodes: [ep3], episode_source: "manual", manual: true }],
          problems: [],
        });
        return current;
      },
      "POST http://localhost:3000/api/v1/packages/3/import": () => pkg({ import_state: "pending" }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <ReviewPage
          packages={[pkg({ import_state: "needs_review" }), pkg({ id: 9, import_state: "imported" })]}
        />
      </ToastProvider>,
    );
    const section = await screen.findByTestId("review-package");
    expect(screen.getAllByTestId("review-package")).toHaveLength(1); // the imported one isn't listed
    expect(within(section).getByTestId("review-target")).toHaveTextContent("Series: Superman (1941)");
    expect(within(section).getByTestId("review-problems")).toHaveTextContent("no episode match");
    expect(within(section).getByTestId("review-rejections")).toHaveTextContent("Unknown Series");
    const importButton = within(section).getByRole("button", { name: "Import" });
    expect(importButton).toBeDisabled();

    await user.selectOptions(within(section).getByTestId("episode-select"), "8");
    await waitFor(() => expect(importButton).toBeEnabled());
    const patch = calls.find((c) => c.method === "PATCH");
    expect(patch?.body).toEqual({ files: [{ path: baseFile.path, episode_ids: [8] }] });

    await user.click(importButton);
    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/import"))).toBe(true),
    );
  });

  it("asks for an explicit replace when the movie already has a file", async () => {
    const movie = review({
      target: { app: "radarr", id: 1, title: "Big Buck Bunny (2008)" },
      series_episodes: null,
      existing_file: {
        relative_path: "Big.Buck.Bunny.2008.mkv",
        quality: "Bluray-1080p",
        languages: ["English"],
      },
      needs_replace_confirmation: true,
      problems: ["the movie already has a file: confirm the replacement"],
      files: [
        {
          ...baseFile,
          rejections: ["Not an upgrade for existing movie file."],
          episodes: undefined,
        },
      ],
    });
    const calls = mockFetch({
      "GET http://localhost:3000/api/v1/packages/3/review": () => movie,
      "PATCH http://localhost:3000/api/v1/packages/3/review": () => ({
        ...movie,
        replace_existing: true,
        problems: [],
      }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <ReviewPage packages={[pkg({ import_state: "needs_review" })]} />
      </ToastProvider>,
    );
    const box = await screen.findByTestId("replace-existing");
    expect(box).toHaveTextContent("Bluray-1080p");
    expect(screen.queryByTestId("episode-select")).toBeNull();
    await user.click(within(box).getByRole("checkbox"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Import" })).toBeEnabled());
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ replace_existing: true });
    expect(within(box).getByRole("checkbox")).toBeChecked();
  });

  it("unticks the replace confirmation again when saving it fails", async () => {
    const movie = review({
      target: { app: "radarr", id: 1, title: "Big Buck Bunny (2008)" },
      series_episodes: null,
      existing_file: { relative_path: "Big.Buck.Bunny.2008.mkv", quality: null, languages: [] },
      needs_replace_confirmation: true,
      problems: ["the movie already has a file: confirm the replacement"],
    });
    mockFetch({
      "GET http://localhost:3000/api/v1/packages/3/review": () => movie,
      "PATCH http://localhost:3000/api/v1/packages/3/review": () =>
        new Response(JSON.stringify({ detail: "nope" }), { status: 409 }),
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <ReviewPage packages={[pkg({ import_state: "needs_review" })]} />
      </ToastProvider>,
    );
    const box = await screen.findByTestId("replace-existing");
    await user.click(within(box).getByRole("checkbox"));
    await waitFor(() => expect(within(box).getByRole("checkbox")).not.toBeChecked());
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
  });

  it("has an empty state", () => {
    render(
      <ToastProvider>
        <ReviewPage packages={[]} />
      </ToastProvider>,
    );
    expect(screen.getByTestId("review-empty")).toHaveTextContent("Nothing to review");
  });
});

describe("Queue target column", () => {
  it("shows the target, the import state and why it needs review", async () => {
    const onReview = vi.fn();
    const user = userEvent.setup();
    render(
      <TargetLine
        pkg={pkg({
          target: { app: "sonarr", id: 1, title: "Superman (1941)" },
          import_state: "needs_review",
          import_summary: {
            files: 2,
            imported: 0,
            failed: 0,
            reasons: ["x.mkv: no episode match"],
            error: null,
            needs_replace_confirmation: false,
          },
        })}
        onReview={onReview}
      />,
    );
    expect(screen.getByTestId("target-title")).toHaveTextContent("Superman (1941)");
    expect(screen.getByTestId("import-state")).toHaveTextContent("needs review");
    expect(screen.getByTestId("target-line")).toHaveTextContent("x.mkv: no episode match");
    await user.click(screen.getByRole("button", { name: "Review" }));
    expect(onReview).toHaveBeenCalled();
  });

  it("is hidden without a target", () => {
    const { container } = render(<TargetLine pkg={pkg({ target: null })} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Target picker", () => {
  it("searches the library, and looks up and adds a new movie (no search)", async () => {
    const calls = mockFetch({
      "GET http://localhost:3000/api/v1/targets/radarr/library": () => ({ items: [] }),
      "GET http://localhost:3000/api/v1/targets/radarr/lookup": () => ({
        items: [
          { app: "radarr", id: null, title: "Big Buck Bunny", year: 2008, tmdb_id: 10378, in_library: false },
        ],
      }),
      "GET http://localhost:3000/api/v1/targets/radarr/options": () => ({
        root_folders: [
          { id: 1, path: "/data/movies" },
          { id: 2, path: "/data/kids" },
        ],
        quality_profiles: [
          { id: 1, name: "Any" },
          { id: 4, name: "HD-1080p" },
        ],
        languages: [],
        defaults: { root_folder: "/data/kids", quality_profile: "HD-1080p", language: "Spanish (Latino)" },
      }),
      "POST http://localhost:3000/api/v1/targets/radarr": () => ({
        added: true,
        item: { app: "radarr", id: 5, title: "Big Buck Bunny", year: 2008, tmdb_id: 10378, in_library: true },
      }),
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <TargetPicker value={null} onChange={onChange} />
      </ToastProvider>,
    );
    await user.type(screen.getByLabelText("Search title"), "tmdb:10378");
    await user.click(screen.getByRole("button", { name: "Search library" }));
    expect(await screen.findByText(/Nothing in the library matches/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Look up new" }));
    await user.click(await screen.findByRole("button", { name: "Add…" }));
    // The defaults from Settings are preselected; the user can still pick another root folder.
    const form = await screen.findByTestId("target-add-form");
    await waitFor(() => expect(within(form).getByLabelText("Root folder")).toHaveValue("/data/kids"));
    expect(within(form).getByLabelText("Quality profile")).toHaveValue("4");
    await user.selectOptions(within(form).getByLabelText("Root folder"), "/data/movies");
    await user.click(within(form).getByRole("button", { name: "Add and use" }));
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith(
        expect.objectContaining({ app: "radarr", id: 5, title: "Big Buck Bunny (2008)" }),
      ),
    );
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      tmdb_id: 10378,
      root_folder: "/data/movies",
      quality_profile: "4",
    });
  });

  it("warns when the picked movie already has a file", () => {
    render(
      <ToastProvider>
        <TargetPicker
          value={{
            app: "radarr",
            id: 1,
            title: "Big Buck Bunny (2008)",
            item: {
              app: "radarr",
              id: 1,
              title: "Big Buck Bunny",
              year: 2008,
              in_library: true,
              has_file: true,
              file: { quality: "Bluray-1080p", languages: ["English"], size: 1, relative_path: "x.mkv" },
            },
          }}
          onChange={() => {}}
        />
      </ToastProvider>,
    );
    expect(screen.getByTestId("target-has-file")).toHaveTextContent("Bluray-1080p");
  });
});

describe("Lidarr (albums)", () => {
  const owned = { id: 579, disc: 1, number: 1, title: "999,999", has_file: true };
  const discipline = { id: 582, disc: 1, number: 4, title: "Discipline", has_file: false };
  const slipTracks = [owned, discipline];
  const track = {
    ...baseFile,
    path: "/data/downloads/ferryarr/4-nin/Pista-desconocida.mp3",
    relative_path: "Pista-desconocida.mp3",
    quality_name: "MP3-128",
    languages: [],
    parsed_languages: [],
    rejections: ["Couldn't find similar album for [/data/downloads/ferryarr/4-nin]"],
    episodes: undefined,
    tracks: [],
    track_source: null,
    track_guess: null,
  };
  const albumReview = (over: Partial<ReviewPayload> = {}): ReviewPayload =>
    review({
      target: { app: "lidarr", id: 3, title: "Nine Inch Nails - The Slip (2008)" },
      language: null,
      series_episodes: null,
      album_tracks: slipTracks,
      existing_tracks: [],
      release: { id: 51, title: "The Slip", format: "CD, Digital Media", track_count: 15 },
      files: [track],
      problems: ["Pista-desconocida.mp3: no track match"],
      ...over,
    });

  it("picks a track for an unmatched file, with no language field", async () => {
    let current = albumReview();
    const calls = mockFetch({
      "GET http://localhost:3000/api/v1/packages/3/review": () => current,
      "GET http://localhost:3000/api/v1/targets/lidarr/options": () => ({
        root_folders: [],
        quality_profiles: [],
        languages: [],
        qualities: [{ id: 22, name: "MP3-128" }],
        defaults: { root_folder: null, quality_profile: null, language: null },
      }),
      "PATCH http://localhost:3000/api/v1/packages/3/review": () => {
        current = albumReview({
          files: [{ ...track, tracks: [discipline], track_source: "manual", manual: true }],
          problems: [],
        });
        return current;
      },
    });
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <ReviewPage packages={[pkg({ import_state: "needs_review" })]} />
      </ToastProvider>,
    );
    const section = await screen.findByTestId("review-package");
    expect(within(section).getByTestId("review-target")).toHaveTextContent(
      "Album: Nine Inch Nails - The Slip (2008)",
    );
    expect(within(section).getByTestId("review-release")).toHaveTextContent("15 tracks");
    expect(within(section).queryByTestId("language-select")).toBeNull();
    expect(within(section).getByText("Not used for music")).toBeInTheDocument();
    const select = within(section).getByTestId("track-select");
    expect(select).toHaveTextContent("1. 999,999 (has a file)");
    await user.selectOptions(select, "582");
    await waitFor(() => expect(within(section).getByRole("button", { name: "Import" })).toBeEnabled());
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({
      files: [{ path: track.path, track_ids: [582] }],
    });
    expect(within(section).getByTestId("track-source")).toHaveTextContent("matched by manual");
  });

  it("asks before replacing tracks that already have a file", async () => {
    mockFetch({
      "GET http://localhost:3000/api/v1/packages/3/review": () =>
        albumReview({
          files: [{ ...track, tracks: [owned], track_source: "tags" }],
          existing_tracks: [{ ...owned, file: "Pista-desconocida.mp3" }],
          needs_replace_confirmation: true,
          problems: ["1 track(s) already have a file: confirm the replacement"],
        }),
    });
    render(
      <ToastProvider>
        <ReviewPage packages={[pkg({ import_state: "needs_review" })]} />
      </ToastProvider>,
    );
    const box = await screen.findByTestId("replace-existing");
    expect(box).toHaveTextContent("Replace the existing track file");
    expect(box).toHaveTextContent("1. 999,999 (by Pista-desconocida.mp3)");
  });

  it("looks up an album and adds it by its MusicBrainz id (no search)", async () => {
    const calls = mockFetch({
      "GET http://localhost:3000/api/v1/targets/lidarr/lookup": () => ({
        items: [
          {
            app: "lidarr",
            id: null,
            title: "The Slip",
            year: 2008,
            artist: "Nine Inch Nails",
            artist_id: null,
            mb_album_id: "5990b23f-6412-3eaf-989c-a4831f4f95f7",
            album_type: "Album",
            in_library: false,
            tracks: 15,
          },
        ],
      }),
      "GET http://localhost:3000/api/v1/targets/lidarr/options": () => ({
        root_folders: [{ id: 1, path: "/data/music" }],
        quality_profiles: [
          { id: 1, name: "Any" },
          { id: 2, name: "Lossless" },
        ],
        metadata_profiles: [
          { id: 1, name: "Standard" },
          { id: 2, name: "None" },
        ],
        languages: [],
        defaults: { root_folder: null, quality_profile: "Lossless", language: null },
      }),
      "POST http://localhost:3000/api/v1/targets/lidarr": () => ({
        added: true,
        item: {
          app: "lidarr",
          id: 52,
          title: "The Slip",
          year: 2008,
          artist: "Nine Inch Nails",
          artist_id: 6,
          in_library: true,
          tracks: 15,
          track_files: 0,
        },
      }),
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <TargetPicker value={null} onChange={onChange} initialApp="lidarr" />
      </ToastProvider>,
    );
    expect(screen.getByLabelText("Search title")).toHaveAttribute(
      "placeholder",
      "Artist and album, or lidarr:<MusicBrainz album id>",
    );
    await user.type(screen.getByLabelText("Search title"), "nine inch nails slip");
    await user.click(screen.getByRole("button", { name: "Look up new" }));
    const row = await screen.findByTestId("target-result");
    expect(row).toHaveTextContent("Nine Inch Nails - The Slip (2008)");
    expect(row).toHaveTextContent("Not in the library yet");
    await user.click(within(row).getByRole("button", { name: "Add…" }));
    const form = await screen.findByTestId("target-add-form");
    await waitFor(() => expect(within(form).getByLabelText("Quality profile")).toHaveValue("2"));
    await user.selectOptions(within(form).getByLabelText("Metadata profile"), "2");
    await user.click(within(form).getByRole("button", { name: "Add and use" }));
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith(
        expect.objectContaining({ app: "lidarr", id: 52, title: "Nine Inch Nails - The Slip (2008)" }),
      ),
    );
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      mb_album_id: "5990b23f-6412-3eaf-989c-a4831f4f95f7",
      root_folder: "/data/music",
      quality_profile: "2",
      metadata_profile: "2",
    });
  });

  it("adds an album of a known artist without asking for folders", async () => {
    const calls = mockFetch({
      "GET http://localhost:3000/api/v1/targets/lidarr/lookup": () => ({
        items: [
          {
            app: "lidarr",
            id: null,
            title: "Broken",
            year: 1992,
            artist: "Nine Inch Nails",
            artist_id: 1,
            mb_album_id: "aaaaaaaa-0000-0000-0000-000000000001",
            album_type: "EP",
            in_library: false,
          },
        ],
      }),
      "GET http://localhost:3000/api/v1/targets/lidarr/options": () => ({
        root_folders: [],
        quality_profiles: [],
        languages: [],
        defaults: { root_folder: null, quality_profile: null, language: null },
      }),
      "POST http://localhost:3000/api/v1/targets/lidarr": () => ({
        added: true,
        item: {
          app: "lidarr",
          id: 60,
          title: "Broken",
          year: 1992,
          artist: "Nine Inch Nails",
          in_library: true,
        },
      }),
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <TargetPicker value={null} onChange={onChange} initialApp="lidarr" />
      </ToastProvider>,
    );
    await user.type(screen.getByLabelText("Search title"), "broken");
    await user.click(screen.getByRole("button", { name: "Look up new" }));
    const row = await screen.findByTestId("target-result");
    expect(row).toHaveTextContent("Nine Inch Nails - Broken (1992)");
    await user.click(within(row).getByRole("button", { name: "Add…" }));
    const form = await screen.findByTestId("target-add-form");
    expect(form).toHaveTextContent("The artist is already in Lidarr");
    expect(within(form).queryByLabelText("Root folder")).toBeNull();
    await user.click(within(form).getByRole("button", { name: "Add and use" }));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      mb_album_id: "aaaaaaaa-0000-0000-0000-000000000001",
    });
  });
});
