import { useEffect, useState } from "react";
import { Icon } from "../components/icons";
import { Poster } from "../components/Poster";
import { useToast } from "../components/Toasts";
import { Button, EmptyState, PageHeader, SkeletonRows, StatusChip } from "../components/ui";
import { api } from "../lib/api";
import { bytes, when } from "../lib/format";
import type { HistoryFilter, HistoryItem } from "../lib/types";

const FILTERS: { key: HistoryFilter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "imported", label: "Imported" },
  { key: "downloaded", label: "Downloaded only" },
  { key: "failed", label: "Failed" },
];

/** One word for where a finished package ended up. */
export function outcome(item: Pick<HistoryItem, "status" | "import_state">): string {
  if (item.import_state === "imported") return "imported";
  if (item.import_state === "partial") return "partial";
  if (item.status === "failed" || item.import_state === "failed") return "failed";
  return "done";
}

export function HistoryPage() {
  const toast = useToast();
  const [filter, setFilter] = useState<HistoryFilter>("all");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [data, setData] = useState<{ items: HistoryItem[]; counts: Record<HistoryFilter, number> } | null>(
    null,
  );
  const [error, setError] = useState<string | null>(null);

  // Search as you type, a beat after the last key.
  useEffect(() => {
    const t = setTimeout(() => setQuery(q.trim()), 250);
    return () => clearTimeout(t);
  }, [q]);

  useEffect(() => {
    let live = true;
    api
      .history(filter, query)
      .then((d) => {
        if (!live) return;
        setData(d);
        setError(null);
      })
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [filter, query]);

  const remove = async (item: HistoryItem) => {
    try {
      await api.deletePackage(item.id, false);
      setData((d) => (d ? { ...d, items: d.items.filter((x) => x.id !== item.id) } : d));
      toast("Removed from history");
    } catch (e) {
      toast((e as Error).message, "error");
    }
  };

  return (
    <>
      <PageHeader title="History" lede="Finished and failed packages, and what was imported where." />
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <fieldset className="flex flex-wrap gap-1 rounded-md border border-rope bg-hull p-1">
          <legend className="sr-only">Filter history</legend>
          {FILTERS.map((f) => (
            <button
              key={f.key}
              type="button"
              aria-pressed={filter === f.key}
              onClick={() => setFilter(f.key)}
              className={`rounded px-2.5 py-1 text-sm transition-colors ${
                filter === f.key
                  ? "bg-hull-2 text-foam shadow-[inset_0_-2px_0_var(--color-buoy)]"
                  : "text-mist hover:text-foam"
              }`}
              data-testid={`history-filter-${f.key}`}
            >
              {f.label}
              {data && <span className="ml-1.5 text-mist text-xs">{data.counts[f.key] ?? 0}</span>}
            </button>
          ))}
        </fieldset>
        <div className="relative min-w-0 flex-1 basis-56">
          <Icon
            name="search"
            className="-translate-y-1/2 pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 text-mist"
          />
          <label htmlFor="history-search" className="sr-only">
            Search history
          </label>
          <input
            id="history-search"
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search by package or title"
            className="field w-full py-1.5 pl-8"
          />
        </div>
      </div>

      {error && <p className="mb-4 text-flare text-sm">Couldn't load the history: {error}</p>}
      {!data && !error && <SkeletonRows rows={3} label="Loading history" />}
      {data && data.items.length === 0 && (
        <EmptyState
          title={query || filter !== "all" ? "Nothing matches" : "No history yet"}
          testId="history-empty"
        >
          {query || filter !== "all"
            ? "Try another filter or search."
            : "Packages show up here once they finish downloading or importing."}
        </EmptyState>
      )}
      {data && data.items.length > 0 && (
        <ol className="flex flex-col gap-2.5" aria-label="History">
          {data.items.map((item) => (
            <HistoryRow key={item.id} item={item} onRemove={() => remove(item)} />
          ))}
        </ol>
      )}
    </>
  );
}

function HistoryRow({ item, onRemove }: { item: HistoryItem; onRemove: () => void }) {
  const [open, setOpen] = useState(false);
  const state = outcome(item);
  const s = item.import_summary;
  const files = item.import_files ?? [];
  return (
    <li
      className="rounded-lg border border-rope bg-hull"
      data-testid="history-item"
      data-outcome={state}
      data-package-id={item.id}
    >
      <div className="flex gap-3 px-3 py-3 sm:gap-4 sm:px-4">
        {item.target ? (
          <Poster
            src={item.target.poster}
            title={item.target.title ?? ""}
            app={item.target.app}
            className="h-14 w-10"
          />
        ) : (
          <span
            className="flex h-14 w-10 shrink-0 items-center justify-center rounded-sm border border-rope border-dashed text-mist"
            aria-hidden="true"
          >
            <Icon name="folder" />
          </span>
        )}
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <button
              type="button"
              className="condensed min-w-0 flex-1 basis-48 break-words rounded text-left font-semibold text-foam text-lg leading-snug"
              aria-expanded={open}
              onClick={() => setOpen(!open)}
            >
              {item.name}
            </button>
            <StatusChip state={state} />
          </div>
          <p className="text-mist text-sm">
            {item.file_count} {item.file_count === 1 ? "file" : "files"}, {bytes(item.size)}
            {item.target && (
              <>
                {" → "}
                <span className="text-foam">{item.target.title}</span> in{" "}
                {item.target.app === "radarr" ? "Radarr" : "Sonarr"}
              </>
            )}
          </p>
          <p className="text-mist text-xs">
            {item.imported_at
              ? `Imported ${when(item.imported_at)}`
              : item.finished_at
                ? `Finished ${when(item.finished_at)}`
                : `Added ${when(item.created_at)}`}
            {s?.error ? `. ${s.error}` : ""}
          </p>
        </div>
      </div>
      {open && (
        <div className="border-rope border-t px-4 py-3 text-sm sm:px-5" data-testid="history-detail">
          {files.length > 0 ? (
            <ul className="flex flex-col gap-1.5">
              {files.map((f) => (
                <li key={f.path} className="flex flex-col">
                  <span className="break-all text-foam">{f.path}</span>
                  {f.imported_path ? (
                    <span className="break-all text-tide text-xs">→ {f.imported_path}</span>
                  ) : (
                    <span className={`text-xs ${f.state === "failed" ? "text-flare" : "text-mist"}`}>
                      {f.error ?? f.state}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-mist">
              {item.target
                ? "No import details recorded."
                : "Download only: no target, so nothing was imported."}
            </p>
          )}
          <div className="mt-3">
            <Button variant="danger" icon="trash" onClick={onRemove}>
              Remove from history
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}
