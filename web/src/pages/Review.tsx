import { useCallback, useEffect, useState } from "react";
import { type PickedTarget, TargetPicker } from "../components/TargetPicker";
import { useToast } from "../components/Toasts";
import { Button, PageHeader } from "../components/ui";
import { api, type ReviewFilePatch } from "../lib/api";
import { bytes } from "../lib/format";
import type { PackageView, ReviewEpisode, ReviewFile, ReviewPayload } from "../lib/types";

const epLabel = (e: ReviewEpisode) =>
  `S${String(e.season).padStart(2, "0")}E${String(e.episode).padStart(2, "0")}${e.title ? ` ${e.title}` : ""}`;

/** Packages whose import needs a decision: fix matches, language, quality, exclusions, then import. */
export function ReviewPage({ packages }: { packages: PackageView[] }) {
  const waiting = packages.filter((p) =>
    ["needs_review", "failed", "partial"].includes(p.import_state ?? ""),
  );
  return (
    <>
      <PageHeader title="Needs review" />
      {waiting.length === 0 && (
        <div
          className="rounded-lg border border-rope border-dashed px-6 py-14 text-center"
          data-testid="review-empty"
        >
          <p className="condensed mb-1 font-semibold text-foam text-xl">Nothing to review</p>
          <p className="text-mist text-sm">
            Packages land here when ferryarr can't import every file on its own.
          </p>
        </div>
      )}
      <div className="flex flex-col gap-5">
        {waiting.map((p) => (
          <ReviewPackage key={p.id} pkg={p} />
        ))}
      </div>
    </>
  );
}

function ReviewPackage({ pkg }: { pkg: PackageView }) {
  const toast = useToast();
  const [review, setReview] = useState<ReviewPayload | null>(null);
  const [busy, setBusy] = useState(false);
  const [changing, setChanging] = useState(false);

  const load = useCallback(async () => {
    try {
      setReview(await api.review(pkg.id));
    } catch (e) {
      toast((e as Error).message, "error");
    }
  }, [pkg.id, toast]);

  // Reload whenever the package's import state or summary changes (SSE drives the package view).
  const stamp = `${pkg.import_state}-${JSON.stringify(pkg.import_summary ?? null)}`;
  // biome-ignore lint/correctness/useExhaustiveDependencies: `stamp` is the trigger
  useEffect(() => {
    load();
  }, [load, stamp]);

  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    setBusy(true);
    try {
      const r = await fn();
      if (r && typeof r === "object" && "files" in r && "problems" in r) setReview(r as ReviewPayload);
      if (ok) toast(ok);
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(false);
    }
  };

  const patchFile = (f: ReviewFile, patch: Omit<ReviewFilePatch, "path">) =>
    act(() => api.patchReview(pkg.id, { files: [{ path: f.path, ...patch }] }));

  const setTarget = (t: PickedTarget | null) => {
    if (!t) return;
    setChanging(false);
    act(() => api.setTarget(pkg.id, { app: t.app, id: t.id }), `Target set to ${t.title}`);
  };

  if (!review)
    return <section className="rounded-lg border border-rope bg-hull px-5 py-4 text-mist">Loading…</section>;

  return (
    <section
      className="rounded-lg border border-rope bg-hull"
      data-testid="review-package"
      data-package-id={pkg.id}
      aria-label={`Review ${pkg.name}`}
    >
      <div className="flex flex-col gap-2 border-rope border-b px-4 py-3 sm:px-5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="condensed mr-auto font-semibold text-foam text-lg">{pkg.name}</h2>
          <span className="text-haze text-sm" data-testid="review-state">
            {review.import_state.replace("_", " ")}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-mist">Target:</span>
          <span className="text-foam" data-testid="review-target">
            {review.target
              ? `${review.target.app === "radarr" ? "Movie" : "Series"}: ${review.target.title}`
              : "none"}
          </span>
          <Button onClick={() => setChanging(!changing)} aria-expanded={changing}>
            Change target
          </Button>
          {review.language && <span className="text-mist">Language: {review.language.name}</span>}
        </div>
        {changing && <TargetPicker value={null} onChange={setTarget} />}
        {review.error && <p className="text-flare text-sm">{review.error}</p>}
        {review.existing_file && (
          <label
            className="flex items-center gap-2 rounded-md bg-water/60 px-3 py-2 text-sm"
            data-testid="replace-existing"
          >
            <input
              type="checkbox"
              checked={review.replace_existing}
              onChange={(e) => act(() => api.patchReview(pkg.id, { replace_existing: e.target.checked }))}
              className="h-4 w-4 accent-[var(--color-buoy)]"
            />
            <span>
              Replace the existing file{" "}
              <span className="text-mist">
                ({review.existing_file.relative_path}, {review.existing_file.quality ?? "?"},{" "}
                {review.existing_file.languages.join(", ") || "no language"})
              </span>
            </span>
          </label>
        )}
        {review.problems.length > 0 && (
          <ul className="list-disc pl-5 text-haze text-sm" data-testid="review-problems">
            {review.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        )}
      </div>
      <ul className="divide-y divide-rope">
        {review.files.map((f) => (
          <ReviewFileRow
            key={f.path}
            file={f}
            episodes={review.series_episodes}
            sonarr={review.target?.app === "sonarr"}
            busy={busy}
            onPatch={(patch) => patchFile(f, patch)}
          />
        ))}
      </ul>
      <div className="flex flex-wrap gap-2 px-4 py-3 sm:px-5">
        <Button
          variant="primary"
          disabled={busy || review.problems.length > 0}
          onClick={() => act(() => api.importPackage(pkg.id), "Import started")}
        >
          Import
        </Button>
        <Button disabled={busy} onClick={() => act(() => api.rescan(pkg.id), "Scanning again")}>
          Rescan
        </Button>
      </div>
    </section>
  );
}

function ReviewFileRow({
  file,
  episodes,
  sonarr,
  busy,
  onPatch,
}: {
  file: ReviewFile;
  episodes: ReviewEpisode[] | null;
  sonarr: boolean;
  busy: boolean;
  onPatch: (patch: Omit<ReviewFilePatch, "path">) => void;
}) {
  const [lang, setLang] = useState(file.languages[0]?.name ?? "");
  const current = file.episodes?.[0]?.id ?? "";
  return (
    <li
      className={`flex flex-col gap-1.5 px-4 py-3 text-sm sm:px-5 ${file.excluded ? "opacity-60" : ""}`}
      data-testid="review-file"
      data-excluded={file.excluded}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="min-w-0 flex-1 truncate text-foam" title={file.relative_path}>
          {file.relative_path}
        </span>
        <span className="text-mist">{bytes(file.size)}</span>
        <span className="text-mist">{file.quality_name ?? "no quality"}</span>
        <label className="flex items-center gap-1.5 text-mist">
          <input
            type="checkbox"
            checked={!file.excluded}
            disabled={busy}
            onChange={(e) => onPatch({ excluded: !e.target.checked })}
            className="h-4 w-4 accent-[var(--color-buoy)]"
          />
          Import
        </label>
      </div>
      {file.excluded && file.exclude_reason && (
        <p className="text-mist text-xs">Excluded: {file.exclude_reason}</p>
      )}
      {file.rejections.length > 0 && (
        <p className="text-haze text-xs" data-testid="review-rejections">
          {/* The *arr's own warnings: the explicit import still goes ahead. */}
          Warnings from the *arr: {file.rejections.join("; ")}
        </p>
      )}
      {file.state === "failed" && file.error && <p className="text-flare text-xs">{file.error}</p>}
      {file.state === "imported" && file.imported_path && (
        <p className="text-tide text-xs">Imported to {file.imported_path}</p>
      )}
      {!file.excluded && (
        <div className="flex flex-wrap items-center gap-2">
          {sonarr && episodes && (
            <>
              <label className="sr-only" htmlFor={`ep-${file.path}`}>
                Episode for {file.relative_path}
              </label>
              <select
                id={`ep-${file.path}`}
                value={current}
                disabled={busy}
                onChange={(e) => onPatch({ episode_ids: e.target.value ? [Number(e.target.value)] : [] })}
                className="rounded-md border border-rope bg-water px-2 py-1 text-foam text-sm"
                data-testid="episode-select"
              >
                <option value="">No episode</option>
                {episodes.map((e) => (
                  <option key={e.id} value={e.id}>
                    {epLabel(e)}
                    {e.has_file ? " (has a file)" : ""}
                  </option>
                ))}
              </select>
              {file.episodes && file.episodes.length > 1 && (
                <span className="text-mist text-xs">{file.episodes.map(epLabel).join(", ")}</span>
              )}
              {file.episode_source && (
                <span className="text-mist text-xs">matched by: {file.episode_source}</span>
              )}
            </>
          )}
          <label className="sr-only" htmlFor={`lang-${file.path}`}>
            Language for {file.relative_path}
          </label>
          <input
            id={`lang-${file.path}`}
            value={lang}
            onChange={(e) => setLang(e.target.value)}
            onBlur={() => lang && lang !== file.languages[0]?.name && onPatch({ language: lang })}
            className="w-44 rounded-md border border-rope bg-water px-2 py-1 text-foam text-sm"
          />
        </div>
      )}
    </li>
  );
}
