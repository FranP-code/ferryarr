import { useCallback, useEffect, useId, useState } from "react";
import { Icon } from "../components/icons";
import { Poster } from "../components/Poster";
import { type PickedTarget, TargetPicker } from "../components/TargetPicker";
import { useToast } from "../components/Toasts";
import { Button, EmptyState, PageHeader, SkeletonRows, StatusChip, Toggle } from "../components/ui";
import { api, type ReviewFilePatch } from "../lib/api";
import { bytes } from "../lib/format";
import type {
  ArrApp,
  PackageView,
  ReviewEpisode,
  ReviewFile,
  ReviewPayload,
  ReviewTrack,
  TargetOptions,
} from "../lib/types";

const pad = (n: number) => String(n).padStart(2, "0");
export const epCode = (e: Pick<ReviewEpisode, "season" | "episode">) => `S${pad(e.season)}E${pad(e.episode)}`;
const epLabel = (e: ReviewEpisode) => `${epCode(e)}${e.title ? ` ${e.title}` : ""}`;
/** "1. Title", or "2-03. Title" on a multi-disc release. */
export const trackLabel = (t: ReviewTrack, multiDisc = false) =>
  `${multiDisc && t.disc ? `${t.disc}-${pad(t.number ?? 0)}` : (t.number ?? "?")}. ${t.title ?? "Untitled"}`;
const KIND: Record<ArrApp, string> = { radarr: "Movie", sonarr: "Series", lidarr: "Album" };

export const REVIEW_STATES = ["needs_review", "failed", "partial"];

/** Packages whose import needs a decision: fix matches, language, quality, exclusions, then import. */
export function ReviewPage({ packages, loaded = true }: { packages: PackageView[]; loaded?: boolean }) {
  const waiting = packages.filter((p) => REVIEW_STATES.includes(p.import_state ?? ""));
  return (
    <>
      <PageHeader
        title="Needs review"
        lede="Packages land here when ferryarr can't match every file on its own, or the import needs your OK."
      />
      {!loaded && <SkeletonRows rows={2} label="Loading packages to review" />}
      {loaded && waiting.length === 0 && (
        <EmptyState title="Nothing to review" testId="review-empty">
          Every package with a target imported on its own. Ones that need a decision show up here.
        </EmptyState>
      )}
      <div className="flex flex-col gap-6">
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
  const [options, setOptions] = useState<TargetOptions | null>(null);
  const [busy, setBusy] = useState(false);
  const [changing, setChanging] = useState(false);
  const app = review?.target?.app;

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

  useEffect(() => {
    if (!app) return;
    let live = true;
    api
      .targetOptions(app)
      .then((o) => live && setOptions(o))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [app]);

  const act = async (fn: () => Promise<unknown>, ok?: string): Promise<boolean> => {
    setBusy(true);
    try {
      const r = await fn();
      if (r && typeof r === "object" && "files" in r && "problems" in r) setReview(r as ReviewPayload);
      if (ok) toast(ok);
      return true;
    } catch (e) {
      toast((e as Error).message, "error");
      return false;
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

  if (!review) return <SkeletonRows rows={1} label={`Loading ${pkg.name}`} />;

  const included = review.files.filter((f) => !f.excluded).length;
  const blocked = review.problems.length > 0;

  return (
    <section
      className="rounded-lg border border-rope bg-hull"
      data-testid="review-package"
      data-package-id={pkg.id}
      aria-label={`Review ${pkg.name}`}
    >
      <div className="flex gap-4 border-rope border-b px-4 py-4 sm:px-5">
        {review.target && (
          <Poster
            src={pkg.target?.poster}
            title={review.target.title ?? ""}
            app={review.target.app}
            className="h-20 w-14"
          />
        )}
        <div className="flex min-w-0 flex-1 flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="condensed mr-auto break-words font-semibold text-foam text-xl">{pkg.name}</h2>
            <span data-testid="review-state">
              <StatusChip state={review.import_state} />
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-sm">
            <span className="text-foam" data-testid="review-target">
              {review.target ? `${KIND[review.target.app]}: ${review.target.title}` : "No target yet"}
            </span>
            <Button className="py-0.5" onClick={() => setChanging(!changing)} aria-expanded={changing}>
              {review.target ? `Change ${KIND[review.target.app].toLowerCase()}` : "Pick a target"}
            </Button>
            {review.language && <span className="text-mist">Default language: {review.language.name}</span>}
            {review.release && (
              <span className="text-mist" data-testid="review-release">
                Release: {review.release.title}
                {review.release.format ? `, ${review.release.format}` : ""}
                {review.release.track_count ? `, ${review.release.track_count} tracks` : ""}
              </span>
            )}
          </div>
        </div>
      </div>

      {(changing || !review.target) && (
        <div className="border-rope border-b px-4 py-3 sm:px-5">
          <TargetPicker value={null} onChange={setTarget} initialApp={review.target?.app ?? "radarr"} />
        </div>
      )}

      {(review.error ||
        review.existing_file ||
        (review.existing_tracks?.length ?? 0) > 0 ||
        review.problems.length > 0) && (
        <div className="flex flex-col gap-3 border-rope border-b px-4 py-3 sm:px-5">
          {review.error && <p className="text-flare text-sm">{review.error}</p>}
          {(review.existing_file || (review.existing_tracks?.length ?? 0) > 0) && (
            <ReplaceConfirm
              review={review}
              busy={busy}
              onChange={(v) => act(() => api.patchReview(pkg.id, { replace_existing: v }))}
            />
          )}
          {review.problems.length > 0 && (
            <div className="flex gap-2 text-haze text-sm" data-testid="review-problems">
              <Icon name="warn" className="mt-0.5 h-4 w-4" />
              <ul className="flex flex-col gap-0.5">
                {review.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      <ul aria-label={`Files in ${pkg.name}`}>
        {review.files.map((f) => (
          <ReviewFileRow
            key={f.path}
            file={f}
            episodes={review.series_episodes}
            sonarr={review.target?.app === "sonarr"}
            tracks={review.target?.app === "lidarr" ? (review.album_tracks ?? []) : null}
            movieTitle={review.target?.app === "radarr" ? review.target.title : null}
            options={options}
            busy={busy}
            onPatch={(patch) => patchFile(f, patch)}
          />
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-2 border-rope border-t px-4 py-3 sm:px-5">
        <Button
          variant="primary"
          disabled={busy || blocked || included === 0}
          onClick={() => act(() => api.importPackage(pkg.id), "Import started")}
        >
          Import
        </Button>
        <Button disabled={busy} icon="retry" onClick={() => act(() => api.rescan(pkg.id), "Scanning again")}>
          Rescan
        </Button>
        <span className="ml-auto text-mist text-xs">
          {included} of {review.files.length} {review.files.length === 1 ? "file" : "files"} selected
          {blocked ? ": fix the problems above first" : ""}
        </span>
      </div>
    </section>
  );
}

function ReplaceConfirm({
  review,
  busy,
  onChange,
}: {
  review: ReviewPayload;
  busy: boolean;
  onChange: (v: boolean) => Promise<boolean>;
}) {
  // Optimistic: show the tick right away, then follow the server's value once it reloads.
  const [checked, setChecked] = useState(review.replace_existing);
  useEffect(() => setChecked(review.replace_existing), [review.replace_existing]);
  const ex = review.existing_file;
  const tracks = review.existing_tracks ?? [];
  if (!ex && tracks.length === 0) return null;
  return (
    <label
      className={`flex items-start gap-3 rounded-md border px-3 py-2.5 text-sm ${
        checked ? "border-buoy/60 bg-buoy/10" : "border-haze/50 bg-water/60"
      }`}
      data-testid="replace-existing"
    >
      <input
        type="checkbox"
        checked={checked}
        disabled={busy}
        onChange={(e) => {
          const v = e.target.checked;
          setChecked(v);
          onChange(v).then((ok) => {
            if (!ok) setChecked(!v);
          });
        }}
        className="mt-0.5 h-4 w-4 accent-[var(--color-buoy)]"
      />
      {ex ? (
        <span>
          <span className="font-medium text-foam">Replace the existing file</span>
          <span className="block text-mist">
            {ex.relative_path}, {ex.quality ?? "unknown quality"}, {ex.languages.join(", ") || "no language"}.
            Radarr keeps one file per movie: the current one is deleted when this imports.
          </span>
        </span>
      ) : (
        <span>
          <span className="font-medium text-foam">
            Replace the existing {tracks.length === 1 ? "track file" : `${tracks.length} track files`}
          </span>
          <span className="block text-mist">
            {tracks.map((t) => `${trackLabel(t)} (by ${t.file})`).join("; ")}. Lidarr deletes the current
            files when this imports.
          </span>
        </span>
      )}
    </label>
  );
}

function ReviewFileRow({
  file,
  episodes,
  sonarr,
  tracks = null,
  movieTitle,
  options,
  busy,
  onPatch,
}: {
  file: ReviewFile;
  episodes: ReviewEpisode[] | null;
  sonarr: boolean;
  tracks?: ReviewTrack[] | null;
  movieTitle: string | null;
  options: TargetOptions | null;
  busy: boolean;
  onPatch: (patch: Omit<ReviewFilePatch, "path">) => void;
}) {
  const uid = useId();
  const current = file.episodes ?? [];
  const first = current[0];
  const seasons = [...new Set((episodes ?? []).map((e) => e.season))].sort((a, b) => a - b);
  const [season, setSeason] = useState<number | null>(
    first?.season ?? seasons.find((s) => s > 0) ?? seasons[0] ?? null,
  );
  const [lang, setLang] = useState(file.languages[0]?.name ?? "");
  const inSeason = (episodes ?? []).filter((e) => season === null || e.season === season);
  const langs = Array.isArray(options?.languages) ? options.languages : [];
  const qualities = Array.isArray(options?.qualities) ? options.qualities : [];
  const imported = file.state === "imported";

  return (
    <li
      className={`flex flex-col gap-2 border-rope border-b px-4 py-3.5 text-sm last:border-b-0 sm:px-5 ${file.excluded ? "bg-water/40" : ""}`}
      data-testid="review-file"
      data-excluded={file.excluded}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span
          className={`min-w-0 flex-1 basis-56 break-all ${file.excluded ? "text-mist line-through" : "text-foam"}`}
        >
          {file.relative_path}
        </span>
        <span className="text-mist">{bytes(file.size)}</span>
        {imported ? (
          <StatusChip state="imported" />
        ) : file.state === "failed" ? (
          <StatusChip state="failed" />
        ) : (
          <span className="flex items-center gap-2 text-mist">
            Import
            <Toggle
              checked={!file.excluded}
              disabled={busy}
              onChange={(v) => onPatch({ excluded: !v })}
              label={`Import ${file.relative_path}`}
            />
          </span>
        )}
      </div>
      {file.excluded && file.exclude_reason && (
        <p className="text-mist text-xs">Excluded: {file.exclude_reason}</p>
      )}
      {file.rejections.length > 0 && (
        <p className="text-haze text-xs" data-testid="review-rejections">
          {/* The *arr's own warnings: the explicit import still goes ahead. */}
          Warnings from the *arr (the import goes ahead anyway): {file.rejections.join("; ")}
        </p>
      )}
      {file.state === "failed" && file.error && <p className="text-flare text-xs">{file.error}</p>}
      {imported && file.imported_path && (
        <p className="text-tide text-xs">Imported to {file.imported_path}</p>
      )}
      {!file.excluded && !imported && (
        <div className="grid gap-2 sm:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)]">
          {tracks ? (
            <TrackPicker file={file} tracks={tracks} busy={busy} onPatch={onPatch} />
          ) : sonarr && episodes ? (
            <div className="flex min-w-0 flex-col gap-1">
              <span className="text-mist text-xs">Episode</span>
              <div className="flex min-w-0 gap-1.5">
                <label className="sr-only" htmlFor={`${uid}-season`}>
                  Season for {file.relative_path}
                </label>
                <select
                  id={`${uid}-season`}
                  className="field w-auto shrink-0"
                  value={season ?? ""}
                  disabled={busy}
                  onChange={(e) => setSeason(e.target.value === "" ? null : Number(e.target.value))}
                  data-testid="season-select"
                >
                  {seasons.map((s) => (
                    <option key={s} value={s}>
                      {s === 0 ? "Specials" : `Season ${s}`}
                    </option>
                  ))}
                </select>
                <label className="sr-only" htmlFor={`${uid}-ep`}>
                  Episode for {file.relative_path}
                </label>
                <select
                  id={`${uid}-ep`}
                  value={first?.id ?? ""}
                  disabled={busy}
                  onChange={(e) => onPatch({ episode_ids: e.target.value ? [Number(e.target.value)] : [] })}
                  className="field min-w-0 flex-1"
                  data-testid="episode-select"
                >
                  <option value="">No episode</option>
                  {first && !inSeason.some((e) => e.id === first.id) && (
                    <option value={first.id}>{epLabel(first)}</option>
                  )}
                  {inSeason.map((e) => (
                    <option key={e.id} value={e.id}>
                      {epLabel(e)}
                      {e.has_file ? " (has a file)" : ""}
                    </option>
                  ))}
                </select>
              </div>
              {current.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-xs" data-testid="episode-chips">
                  {current.map((e) => (
                    <span
                      key={e.id}
                      className="inline-flex items-center gap-1 rounded-full border border-rope px-2 py-px text-foam"
                    >
                      {epCode(e)}
                      {current.length > 1 && (
                        <button
                          type="button"
                          className="text-mist hover:text-flare"
                          aria-label={`Remove ${epCode(e)}`}
                          disabled={busy}
                          onClick={() =>
                            onPatch({ episode_ids: current.filter((x) => x.id !== e.id).map((x) => x.id) })
                          }
                        >
                          <Icon name="close" className="h-3 w-3" />
                        </button>
                      )}
                    </span>
                  ))}
                  <label className="sr-only" htmlFor={`${uid}-more`}>
                    Add another episode to {file.relative_path}
                  </label>
                  <select
                    id={`${uid}-more`}
                    className="field py-0.5 text-xs"
                    value=""
                    disabled={busy}
                    onChange={(e) =>
                      e.target.value &&
                      onPatch({ episode_ids: [...current.map((x) => x.id), Number(e.target.value)] })
                    }
                  >
                    <option value="">+ episode</option>
                    {inSeason
                      .filter((e) => !current.some((c) => c.id === e.id))
                      .map((e) => (
                        <option key={e.id} value={e.id}>
                          {epCode(e)}
                        </option>
                      ))}
                  </select>
                  {file.episode_source && <span className="text-mist">matched by {file.episode_source}</span>}
                </div>
              )}
            </div>
          ) : (
            <div className="flex min-w-0 flex-col gap-1">
              <span className="text-mist text-xs">Movie</span>
              <span className="truncate py-1.5 text-foam" data-testid="review-movie">
                {movieTitle ?? file.parsed_movie?.title ?? "No movie"}
              </span>
            </div>
          )}
          {tracks ? (
            <div className="flex min-w-0 flex-col gap-1">
              <span className="text-mist text-xs">Language</span>
              <span className="py-1.5 text-mist">Not used for music</span>
            </div>
          ) : (
            <div className="flex min-w-0 flex-col gap-1">
              <label className="text-mist text-xs" htmlFor={`${uid}-lang`}>
                Language
              </label>
              {langs.length > 0 ? (
                <select
                  id={`${uid}-lang`}
                  className="field"
                  value={lang}
                  disabled={busy}
                  data-testid="language-select"
                  onChange={(e) => {
                    setLang(e.target.value);
                    onPatch({ language: e.target.value });
                  }}
                >
                  {!langs.some((l) => l.name === lang) && <option value={lang}>{lang || "Unknown"}</option>}
                  {langs.map((l) => (
                    <option key={l.id} value={l.name}>
                      {l.name}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id={`${uid}-lang`}
                  className="field"
                  value={lang}
                  onChange={(e) => setLang(e.target.value)}
                  onBlur={() => lang && lang !== file.languages[0]?.name && onPatch({ language: lang })}
                />
              )}
            </div>
          )}
          <div className="flex min-w-0 flex-col gap-1">
            <label className="text-mist text-xs" htmlFor={`${uid}-quality`}>
              Quality
            </label>
            <select
              id={`${uid}-quality`}
              className="field"
              value={file.quality_name ?? ""}
              disabled={busy || qualities.length === 0}
              data-testid="quality-select"
              onChange={(e) => e.target.value && onPatch({ quality: e.target.value })}
            >
              {!qualities.some((q) => q.name === file.quality_name) && (
                <option value={file.quality_name ?? ""}>{file.quality_name ?? "Unknown"}</option>
              )}
              {qualities.map((q) => (
                <option key={q.id} value={q.name}>
                  {q.name}
                </option>
              ))}
            </select>
          </div>
        </div>
      )}
    </li>
  );
}

/** Lidarr: which track(s) of the album's release this file is. */
function TrackPicker({
  file,
  tracks,
  busy,
  onPatch,
}: {
  file: ReviewFile;
  tracks: ReviewTrack[];
  busy: boolean;
  onPatch: (patch: Omit<ReviewFilePatch, "path">) => void;
}) {
  const uid = useId();
  const current = file.tracks ?? [];
  const first = current[0];
  const multiDisc = new Set(tracks.map((t) => t.disc)).size > 1;
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label className="text-mist text-xs" htmlFor={`${uid}-track`}>
        Track
      </label>
      <select
        id={`${uid}-track`}
        value={first?.id ?? ""}
        disabled={busy}
        onChange={(e) => onPatch({ track_ids: e.target.value ? [Number(e.target.value)] : [] })}
        className="field min-w-0"
        data-testid="track-select"
      >
        <option value="">No track</option>
        {first && !tracks.some((t) => t.id === first.id) && (
          <option value={first.id}>{trackLabel(first, multiDisc)}</option>
        )}
        {tracks.map((t) => (
          <option key={t.id} value={t.id}>
            {trackLabel(t, multiDisc)}
            {t.has_file ? " (has a file)" : ""}
          </option>
        ))}
      </select>
      {(file.track_source || (!first && file.track_guess)) && (
        <span className="text-mist text-xs" data-testid="track-source">
          {file.track_source ? `matched by ${file.track_source}` : `read: ${file.track_guess}`}
        </span>
      )}
    </div>
  );
}
