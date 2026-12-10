import { useEffect, useId, useState } from "react";
import { api } from "../lib/api";
import { bytes } from "../lib/format";
import type { ArrApp, TargetItem, TargetOptions } from "../lib/types";
import { Poster } from "./Poster";
import { useToast } from "./Toasts";
import { Button, Skeleton } from "./ui";

export interface PickedTarget {
  app: ArrApp;
  id: number;
  title: string;
  item: TargetItem;
}

const APP_LABEL: Record<ArrApp, string> = {
  radarr: "Movie (Radarr)",
  sonarr: "Series (Sonarr)",
  lidarr: "Album (Lidarr)",
};
const KIND: Record<ArrApp, string> = { radarr: "Movie", sonarr: "Series", lidarr: "Album" };
const PLACEHOLDER: Record<ArrApp, string> = {
  radarr: "Title, or tmdb:10378",
  sonarr: "Title, or tvdb:102621",
  lidarr: "Artist and album, or lidarr:<MusicBrainz album id>",
};

export function targetLabel(item: Pick<TargetItem, "title" | "year"> & { artist?: string | null }): string {
  const title = item.artist ? `${item.artist} - ${item.title}` : item.title;
  return item.year && !title.includes(`(${item.year})`) ? `${title} (${item.year})` : title;
}

/** One line about what the *arr already has for this item. */
export function libraryNote(item: TargetItem): string {
  if (!item.in_library) return "Not in the library yet";
  if (item.app === "radarr") {
    if (!item.has_file) return "In the library, no file";
    const f = item.file;
    const parts = [
      f?.quality,
      f?.languages?.length ? f.languages.join(", ") : null,
      f?.size ? bytes(f.size) : null,
    ];
    return `Has a file: ${parts.filter(Boolean).join(", ") || "unknown quality"}`;
  }
  if (item.app === "lidarr") {
    const kind = item.album_type && item.album_type !== "Album" ? `${item.album_type}, ` : "";
    return `${kind}${item.track_files ?? 0} of ${item.tracks ?? "?"} tracks on disk`;
  }
  return `${item.episode_files ?? 0} of ${item.episodes ?? "?"} episodes on disk`;
}

/** Search the *arr library, or look up something new and add it (monitored, never searched). */
export function TargetPicker({
  value,
  onChange,
  initialApp = "radarr",
}: {
  value: PickedTarget | null;
  onChange: (t: PickedTarget | null) => void;
  initialApp?: ArrApp;
}) {
  const toast = useToast();
  const uid = useId();
  const [app, setApp] = useState<ArrApp>(initialApp);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<TargetItem[] | null>(null);
  const [mode, setMode] = useState<"library" | "lookup">("library");
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState<TargetItem | null>(null);
  const [confirming, setConfirming] = useState<TargetItem | null>(null);

  const search = async (m: "library" | "lookup") => {
    setBusy(true);
    setMode(m);
    setAdding(null);
    setConfirming(null);
    try {
      const r = m === "library" ? await api.library(app, query) : await api.lookup(app, query);
      setResults(r.items);
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  const use = (item: TargetItem) => {
    if (item.id === null) return;
    onChange({ app, id: item.id, title: targetLabel(item), item });
    setResults(null);
    setAdding(null);
    setConfirming(null);
  };

  const choose = (item: TargetItem) => {
    if (!item.in_library || item.id === null) {
      setAdding(item);
      return;
    }
    if (item.has_file && item.app === "radarr") {
      setConfirming(item);
      return;
    }
    use(item);
  };

  const add = async (item: TargetItem, root: string, profile: string, metadata: string) => {
    setBusy(true);
    try {
      const body =
        app === "radarr"
          ? { tmdb_id: item.tmdb_id ?? undefined }
          : app === "lidarr"
            ? { mb_album_id: item.mb_album_id ?? undefined }
            : { tvdb_id: item.tvdb_id ?? undefined };
      const r = await api.addTarget(app, {
        ...body,
        ...(root ? { root_folder: root } : {}),
        ...(profile ? { quality_profile: profile } : {}),
        ...(metadata ? { metadata_profile: metadata } : {}),
      });
      toast(
        r.added
          ? `Added ${targetLabel(item)} without a search`
          : `${targetLabel(item)} is already in the library`,
      );
      use({ ...r.item, poster: r.item.poster ?? item.poster });
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  if (value) {
    return (
      <div
        className="flex flex-wrap items-center gap-3 rounded-md border border-rope bg-hull px-3 py-2.5 text-sm"
        data-testid="target-picked"
      >
        <Poster src={value.item.poster} title={value.title} app={value.app} className="h-14 w-10" />
        <div className="min-w-0 flex-1">
          <div className="text-mist text-xs">{KIND[value.app]}</div>
          <div className="font-semibold text-foam">{value.title}</div>
          {value.item.has_file && value.app === "radarr" && (
            <div className="text-haze text-xs" data-testid="target-has-file">
              Has a file{value.item.file?.quality ? ` (${value.item.file.quality})` : ""}: the import asks
              before replacing it
            </div>
          )}
        </div>
        <Button onClick={() => onChange(null)}>Change</Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2" data-testid="target-picker">
      <div className="flex flex-wrap gap-2">
        <label className="sr-only" htmlFor={`${uid}-app`}>
          Target app
        </label>
        <select
          id={`${uid}-app`}
          value={app}
          onChange={(e) => {
            setApp(e.target.value as ArrApp);
            setResults(null);
            setAdding(null);
          }}
          className="field"
        >
          {(Object.keys(APP_LABEL) as ArrApp[]).map((a) => (
            <option key={a} value={a}>
              {APP_LABEL[a]}
            </option>
          ))}
        </select>
        <label className="sr-only" htmlFor={`${uid}-q`}>
          Search title
        </label>
        <input
          id={`${uid}-q`}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !(e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              search("library");
            }
          }}
          placeholder={PLACEHOLDER[app]}
          className="field min-w-0 flex-1 basis-48"
        />
        <Button onClick={() => search("library")} disabled={busy} icon="search">
          Search library
        </Button>
        <Button onClick={() => search("lookup")} disabled={busy || !query.trim()}>
          Look up new
        </Button>
      </div>
      {busy && !results && (
        <div className="flex flex-col gap-2 rounded-md border border-rope bg-hull p-3" aria-hidden="true">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      )}
      {results && (
        <ul
          className="max-h-[26rem] overflow-y-auto rounded-md border border-rope bg-hull"
          data-testid="target-results"
        >
          {results.length === 0 && (
            <li className="px-3 py-3 text-mist text-sm">
              {mode === "library" ? "Nothing in the library matches. Try “Look up new”." : "No results."}
            </li>
          )}
          {results.map((item) => {
            const key = `${item.id ?? "new"}-${item.tmdb_id ?? item.tvdb_id ?? item.mb_album_id ?? item.title}`;
            const isAdding = adding === item;
            const isConfirming = confirming === item;
            return (
              <li
                key={key}
                className="border-rope border-b px-3 py-2.5 text-sm last:border-b-0"
                data-testid="target-result"
              >
                <div className="flex items-center gap-3">
                  <Poster src={item.poster} title={item.title} app={item.app} className="h-14 w-10" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium text-foam">{targetLabel(item)}</div>
                    <div
                      className={`text-xs ${item.has_file && item.app === "radarr" ? "text-haze" : "text-mist"}`}
                    >
                      {libraryNote(item)}
                    </div>
                  </div>
                  {!isAdding && !isConfirming && (
                    <Button
                      variant={item.in_library ? "primary" : "quiet"}
                      onClick={() => choose(item)}
                      disabled={busy}
                    >
                      {item.in_library ? "Use" : "Add…"}
                    </Button>
                  )}
                </div>
                {isConfirming && (
                  <div className="mt-2 flex flex-wrap items-center gap-2 rounded-md bg-water/60 px-3 py-2">
                    <span className="mr-auto text-haze text-xs">
                      {targetLabel(item)} already has a file. Importing will ask before replacing it.
                    </span>
                    <Button variant="primary" onClick={() => use(item)}>
                      Use anyway
                    </Button>
                    <Button variant="ghost" onClick={() => setConfirming(null)}>
                      Cancel
                    </Button>
                  </div>
                )}
                {isAdding && (
                  <AddForm
                    app={app}
                    busy={busy}
                    onCancel={() => setAdding(null)}
                    artistKnown={item.app === "lidarr" && Boolean(item.artist_id)}
                    onAdd={(root, profile, metadata) => add(item, root, profile, metadata)}
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Root folder + quality profile (Lidarr: + metadata profile) for a new item, defaults preselected. An album
 * whose artist is already in Lidarr uses the artist's own folder and profiles. */
function AddForm({
  app,
  busy,
  onAdd,
  onCancel,
  artistKnown = false,
}: {
  app: ArrApp;
  busy: boolean;
  onAdd: (root: string, profile: string, metadata: string) => void;
  onCancel: () => void;
  artistKnown?: boolean;
}) {
  const uid = useId();
  const [opts, setOpts] = useState<TargetOptions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [root, setRoot] = useState("");
  const [profile, setProfile] = useState("");
  const [metadata, setMetadata] = useState("");

  useEffect(() => {
    let live = true;
    api
      .targetOptions(app)
      .then((o) => {
        if (!live) return;
        setOpts(o);
        setRoot(o.defaults.root_folder ?? o.root_folders[0]?.path ?? "");
        const want = o.defaults.quality_profile;
        const p =
          o.quality_profiles.find((x) => String(x.id) === want || x.name === want) ?? o.quality_profiles[0];
        setProfile(p ? String(p.id) : "");
        setMetadata(o.metadata_profiles?.[0] ? String(o.metadata_profiles[0].id) : "");
      })
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [app]);

  return (
    <form
      className="mt-2 flex flex-wrap items-end gap-2 rounded-md bg-water/60 px-3 py-2.5"
      data-testid="target-add-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (artistKnown) onAdd("", "", "");
        else onAdd(root, profile, metadata);
      }}
    >
      {error && <p className="w-full text-flare text-xs">{error}</p>}
      {artistKnown ? (
        <p className="mr-auto text-mist text-xs">
          The artist is already in Lidarr: the album goes into its folder, with its profiles.
        </p>
      ) : (
        <AddFields
          uid={uid}
          opts={opts}
          root={root}
          setRoot={setRoot}
          profile={profile}
          setProfile={setProfile}
          metadata={metadata}
          setMetadata={setMetadata}
        />
      )}
      <Button type="submit" variant="primary" disabled={busy || (!opts && !artistKnown)}>
        Add and use
      </Button>
      <Button variant="ghost" onClick={onCancel}>
        Cancel
      </Button>
      <p className="w-full text-mist text-xs">
        Added monitored, without a search: the {KIND[app].toLowerCase()} only gets these files.
      </p>
    </form>
  );
}

function AddFields({
  uid,
  opts,
  root,
  setRoot,
  profile,
  setProfile,
  metadata,
  setMetadata,
}: {
  uid: string;
  opts: TargetOptions | null;
  root: string;
  setRoot: (v: string) => void;
  profile: string;
  setProfile: (v: string) => void;
  metadata: string;
  setMetadata: (v: string) => void;
}) {
  return (
    <>
      <div className="flex min-w-0 flex-1 basis-40 flex-col gap-1">
        <label htmlFor={`${uid}-root`} className="text-mist text-xs">
          Root folder
        </label>
        <select
          id={`${uid}-root`}
          className="field"
          value={root}
          onChange={(e) => setRoot(e.target.value)}
          disabled={!opts}
        >
          {opts?.root_folders.map((r) => (
            <option key={r.id} value={r.path}>
              {r.path}
            </option>
          ))}
        </select>
      </div>
      <div className="flex min-w-0 flex-1 basis-32 flex-col gap-1">
        <label htmlFor={`${uid}-profile`} className="text-mist text-xs">
          Quality profile
        </label>
        <select
          id={`${uid}-profile`}
          className="field"
          value={profile}
          onChange={(e) => setProfile(e.target.value)}
          disabled={!opts}
        >
          {opts?.quality_profiles.map((p) => (
            <option key={p.id} value={String(p.id)}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      {opts?.metadata_profiles && (
        <div className="flex min-w-0 flex-1 basis-32 flex-col gap-1">
          <label htmlFor={`${uid}-metadata`} className="text-mist text-xs">
            Metadata profile
          </label>
          <select
            id={`${uid}-metadata`}
            className="field"
            value={metadata}
            onChange={(e) => setMetadata(e.target.value)}
          >
            {opts.metadata_profiles.map((p) => (
              <option key={p.id} value={String(p.id)}>
                {p.name}
              </option>
            ))}
          </select>
        </div>
      )}
    </>
  );
}
