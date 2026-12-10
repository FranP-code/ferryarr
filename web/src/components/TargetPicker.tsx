import { useState } from "react";
import { api } from "../lib/api";
import type { ArrApp, TargetItem } from "../lib/types";
import { useToast } from "./Toasts";
import { Button } from "./ui";

export interface PickedTarget {
  app: ArrApp;
  id: number;
  title: string;
  item: TargetItem;
}

const APP_LABEL: Record<ArrApp, string> = { radarr: "Movie (Radarr)", sonarr: "Series (Sonarr)" };

export function targetLabel(item: Pick<TargetItem, "title" | "year">): string {
  return item.year && !item.title.includes(`(${item.year})`) ? `${item.title} (${item.year})` : item.title;
}

/** Search the *arr library, or look up something new and add it (monitored, never searched). */
export function TargetPicker({
  value,
  onChange,
}: {
  value: PickedTarget | null;
  onChange: (t: PickedTarget | null) => void;
}) {
  const toast = useToast();
  const [app, setApp] = useState<ArrApp>("radarr");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<TargetItem[] | null>(null);
  const [mode, setMode] = useState<"library" | "lookup">("library");
  const [busy, setBusy] = useState(false);

  const search = async (m: "library" | "lookup") => {
    setBusy(true);
    setMode(m);
    try {
      const r = m === "library" ? await api.library(app, query) : await api.lookup(app, query);
      setResults(r.items);
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  const choose = async (item: TargetItem) => {
    if (item.has_file && !window.confirm(`${targetLabel(item)} already has a file. Use it as the target?`)) {
      return;
    }
    let picked = item;
    if (!item.in_library || item.id === null) {
      setBusy(true);
      try {
        const body =
          app === "radarr" ? { tmdb_id: item.tmdb_id ?? undefined } : { tvdb_id: item.tvdb_id ?? undefined };
        const r = await api.addTarget(app, body);
        picked = r.item;
        toast(
          r.added
            ? `Added ${targetLabel(item)} (no search)`
            : `${targetLabel(item)} is already in the library`,
        );
      } catch (e) {
        toast((e as Error).message, "error");
        return;
      } finally {
        setBusy(false);
      }
    }
    if (picked.id === null) return;
    onChange({ app, id: picked.id, title: targetLabel(picked), item: picked });
    setResults(null);
  };

  if (value) {
    return (
      <div
        className="flex flex-wrap items-center gap-2 rounded-md border border-rope bg-hull px-3 py-2 text-sm"
        data-testid="target-picked"
      >
        <span className="text-mist">{value.app === "radarr" ? "Movie" : "Series"}:</span>
        <span className="font-semibold text-foam">{value.title}</span>
        {value.item.has_file && (
          <span className="text-haze text-xs" data-testid="target-has-file">
            has a file{value.item.file?.quality ? ` (${value.item.file.quality})` : ""}: importing will ask
            before replacing it
          </span>
        )}
        <Button className="ml-auto" onClick={() => onChange(null)}>
          Change
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2" data-testid="target-picker">
      <div className="flex flex-wrap gap-2">
        <label className="sr-only" htmlFor="target-app">
          Target app
        </label>
        <select
          id="target-app"
          value={app}
          onChange={(e) => {
            setApp(e.target.value as ArrApp);
            setResults(null);
          }}
          className="rounded-md border border-rope bg-hull px-2 py-2 text-foam text-sm"
        >
          {(Object.keys(APP_LABEL) as ArrApp[]).map((a) => (
            <option key={a} value={a}>
              {APP_LABEL[a]}
            </option>
          ))}
        </select>
        <label className="sr-only" htmlFor="target-query">
          Search title
        </label>
        <input
          id="target-query"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              search("library");
            }
          }}
          placeholder="Title, or tmdb:10378 / tvdb:102621"
          className="min-w-0 flex-1 rounded-md border border-rope bg-hull px-3 py-2 text-foam text-sm placeholder:text-mist/60 focus:border-buoy focus:outline-none"
        />
        <Button onClick={() => search("library")} disabled={busy}>
          Search library
        </Button>
        <Button onClick={() => search("lookup")} disabled={busy || !query.trim()}>
          Look up new
        </Button>
      </div>
      {results && (
        <ul
          className="divide-y divide-rope rounded-md border border-rope bg-hull"
          data-testid="target-results"
        >
          {results.length === 0 && (
            <li className="px-3 py-2 text-mist text-sm">
              {mode === "library" ? "Nothing in the library matches. Try “Look up new”." : "No results."}
            </li>
          )}
          {results.map((item) => (
            <li
              key={`${item.id ?? "new"}-${item.tmdb_id ?? item.tvdb_id ?? item.title}`}
              className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm"
            >
              <span className="min-w-0 flex-1 truncate text-foam">{targetLabel(item)}</span>
              {item.in_library ? (
                <span className="text-mist text-xs">
                  {item.app === "radarr"
                    ? item.has_file
                      ? `has a file${item.file?.quality ? `: ${item.file.quality}` : ""}${item.file?.languages?.length ? `, ${item.file.languages.join(", ")}` : ""}`
                      : "in library, no file"
                    : `${item.episode_files ?? 0}/${item.episodes ?? "?"} episodes`}
                </span>
              ) : (
                <span className="text-mist text-xs">not in library</span>
              )}
              <Button variant="primary" onClick={() => choose(item)} disabled={busy}>
                {item.in_library ? "Use" : "Add and use"}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
