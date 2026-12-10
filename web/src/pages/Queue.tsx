import { useState } from "react";
import { hostMark } from "../components/HostBadge";
import { useToast } from "../components/Toasts";
import { Button, PageHeader, StateLabel, Waterline } from "../components/ui";
import { api } from "../lib/api";
import { bytes, duration, percent, speed } from "../lib/format";
import { type QueueStore, useCountdown } from "../lib/store";
import type { ArchiveResult, ExtractEvent, FileView, PackageView } from "../lib/types";

export function QueuePage({
  queue,
  onAdd,
  onReview,
}: {
  queue: QueueStore & { reload: () => Promise<void> };
  onAdd: () => void;
  onReview?: () => void;
}) {
  const toast = useToast();
  const q = queue.queue;

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    try {
      await fn();
      if (ok) toast(ok);
    } catch (e) {
      toast((e as Error).message, "error");
    }
  };

  const move = (id: number, delta: number) => {
    const ids = queue.packages.map((p) => p.id);
    const i = ids.indexOf(id);
    const j = i + delta;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j] as number, ids[i] as number];
    run(() => api.reorder(ids));
  };

  return (
    <>
      <PageHeader title="Queue">
        {q && (
          <span className="text-mist text-sm" data-testid="queue-summary">
            {q.running} of {q.max_concurrent} running{q.speed > 0 ? `, ${speed(q.speed)}` : ""}
          </span>
        )}
        {q?.paused ? (
          <Button variant="primary" onClick={() => run(() => api.queue("resume"), "Queue resumed")}>
            Resume queue
          </Button>
        ) : (
          <Button onClick={() => run(() => api.queue("pause"), "Queue paused")}>Pause queue</Button>
        )}
      </PageHeader>

      {q?.paused && (
        <p className="mb-5 rounded-md border border-haze/40 bg-hull px-4 py-3 text-sm" role="status">
          The queue is paused{q.reason ? `: ${q.reason}` : ""}. Nothing new starts until you resume it.
        </p>
      )}

      {queue.loaded && queue.packages.length === 0 && (
        <div className="rounded-lg border border-rope border-dashed px-6 py-14 text-center">
          <p className="condensed mb-1 font-semibold text-foam text-xl">Nothing in the queue</p>
          <p className="mb-5 text-mist text-sm">Paste file-host links and ferryarr downloads them here.</p>
          <Button variant="primary" onClick={onAdd}>
            Add links
          </Button>
        </div>
      )}

      <ol className="flex flex-col gap-4" aria-label="Packages">
        {queue.packages.map((p, i) => (
          <PackageRow
            key={p.id}
            pkg={p}
            first={i === 0}
            last={i === queue.packages.length - 1}
            run={run}
            onMove={(d) => move(p.id, d)}
            extract={queue.extract?.[p.id]}
            onReview={onReview}
          />
        ))}
      </ol>
    </>
  );
}

type Run = (fn: () => Promise<unknown>, ok?: string) => Promise<void>;

function PackageRow({
  pkg,
  first,
  last,
  run,
  onMove,
  extract,
  onReview,
}: {
  pkg: PackageView;
  first: boolean;
  last: boolean;
  run: Run;
  onMove: (delta: number) => void;
  extract?: ExtractEvent;
  onReview?: () => void;
}) {
  const [open, setOpen] = useState(true);
  const [confirming, setConfirming] = useState(false);
  const selected = pkg.files.filter((f) => f.selected);
  const done = selected.filter((f) => f.state === "done").length;
  const pct = percent(pkg.bytes_done, pkg.size);
  const finished = pkg.status === "done" || pkg.status === "failed";
  const brokenLinks = pkg.links.filter((l) => l.state === "failed" || l.state === "offline");

  return (
    <li
      className="rounded-lg border border-rope bg-hull"
      data-testid="package"
      data-package-id={pkg.id}
      data-status={pkg.status}
    >
      <div className="flex flex-col gap-3 px-4 pt-4 pb-3 sm:px-5">
        <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
          <button
            type="button"
            onClick={() => setOpen(!open)}
            aria-expanded={open}
            className="flex w-full min-w-0 items-start gap-2 text-left sm:w-auto sm:flex-1"
          >
            <svg
              viewBox="0 0 24 24"
              className={`mt-1.5 h-3.5 w-3.5 shrink-0 text-mist transition-transform ${open ? "rotate-90" : ""}`}
              fill="none"
              stroke="currentColor"
              strokeWidth="2.5"
              aria-hidden="true"
            >
              <path d="m9 6 6 6-6 6" />
            </svg>
            <span className="min-w-0">
              <span
                className="condensed block truncate font-semibold text-foam text-lg"
                data-testid="package-name"
              >
                {pkg.name}
              </span>
              <span className="text-mist text-sm">
                {done} of {selected.length || "?"} files, {bytes(pkg.bytes_done)} of {bytes(pkg.size)}
                {pkg.speed > 0 && `, ${speed(pkg.speed)}`}
                {pkg.eta !== null && pkg.speed > 0 && `, ${duration(pkg.eta)} left`}
              </span>
            </span>
          </button>
          <div className="flex flex-wrap items-center gap-3">
            <span data-testid="package-status">
              <StateLabel state={pkg.status} />
            </span>
            <div className="flex flex-wrap gap-1.5">
              {!finished &&
                (pkg.paused ? (
                  <Button variant="primary" onClick={() => run(() => api.packageAction(pkg.id, "resume"))}>
                    Resume
                  </Button>
                ) : (
                  <Button onClick={() => run(() => api.packageAction(pkg.id, "pause"))}>Pause</Button>
                ))}
              {(pkg.status === "failed" || brokenLinks.length > 0 || pkg.counts.waiting) && (
                <Button onClick={() => run(() => api.packageAction(pkg.id, "retry"), "Retrying")}>
                  Retry
                </Button>
              )}
              <Button aria-label="Move up" title="Move up" disabled={first} onClick={() => onMove(-1)}>
                ↑
              </Button>
              <Button aria-label="Move down" title="Move down" disabled={last} onClick={() => onMove(1)}>
                ↓
              </Button>
              <Button variant="danger" onClick={() => setConfirming(!confirming)} aria-expanded={confirming}>
                Remove
              </Button>
            </div>
          </div>
        </div>
        <Waterline value={pct} state={pkg.status} moving={pkg.status === "downloading"} />
        {pkg.error && <p className="text-flare text-sm">{pkg.error}</p>}
        <PostStateLine pkg={pkg} extract={extract} run={run} />
        <TargetLine pkg={pkg} onReview={onReview} />
        {confirming && (
          <div className="flex flex-wrap items-center gap-2 rounded-md bg-water/60 px-3 py-2 text-sm">
            <span className="mr-auto text-mist">Remove “{pkg.name}” from the queue?</span>
            <Button onClick={() => run(() => api.deletePackage(pkg.id, false), "Package removed")}>
              Remove, keep files
            </Button>
            <Button
              variant="danger"
              onClick={() => run(() => api.deletePackage(pkg.id, true), "Package and files deleted")}
            >
              Remove and delete files
            </Button>
          </div>
        )}
      </div>
      {open && (
        <ul className="border-rope border-t" aria-label={`Files in ${pkg.name}`}>
          {brokenLinks.map((l) => (
            <li key={`l${l.id}`} className="flex flex-wrap gap-x-3 px-4 py-2 text-sm sm:px-5">
              <span className="min-w-0 flex-1 truncate text-mist">{l.url}</span>
              <StateLabel state={l.state === "offline" ? "offline" : "failed"} />
              {l.error && <span className="w-full text-flare">{l.error}</span>}
            </li>
          ))}
          {pkg.files.length === 0 && brokenLinks.length === 0 && (
            <li className="px-5 py-3 text-mist text-sm">Checking links…</li>
          )}
          {pkg.files.map((f) => (
            <FileRow key={f.id} file={f} run={run} />
          ))}
        </ul>
      )}
    </li>
  );
}

function FileRow({ file, run }: { file: FileView; run: Run }) {
  const countdown = useCountdown(file.state === "waiting" ? file.retry_after : null);
  const pct = percent(file.bytes_done, file.size);
  const terminal = ["done", "failed", "offline"].includes(file.state);
  return (
    <li
      className={`grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1 px-4 py-2.5 text-sm sm:grid-cols-[minmax(0,1fr)_9rem_8rem_11rem] sm:px-5 ${file.selected ? "" : "opacity-45"}`}
      data-testid="file"
      data-file-id={file.id}
      data-state={file.state}
    >
      <div className="min-w-0">
        <div
          className="flex min-w-0 items-center gap-2"
          title={file.rel_path ? `${file.rel_path}/${file.name}` : file.name}
        >
          <HostMark plugin={file.plugin} />
          <span className="truncate text-foam">
            {file.rel_path && <span className="text-mist">{file.rel_path}/</span>}
            {file.name}
          </span>
        </div>
        <div className="mt-1.5 sm:hidden">
          <Waterline value={pct} state={file.state} moving={file.state === "downloading"} />
        </div>
      </div>
      <div className="hidden sm:block">
        <Waterline value={pct} state={file.state} moving={file.state === "downloading"} />
      </div>
      <div className="hidden text-right text-mist sm:block" data-testid="file-progress">
        {file.state === "downloading" ? `${bytes(file.bytes_done)} / ${bytes(file.size)}` : bytes(file.size)}
        {file.state === "downloading" && file.speed > 0 && (
          <div className="text-xs">
            {speed(file.speed)}
            {file.eta !== null && `, ${duration(file.eta)}`}
          </div>
        )}
      </div>
      <div className="flex items-center justify-end gap-2">
        <span data-testid="file-state">
          <StateLabel state={file.state} />
        </span>
        {file.state === "waiting" && countdown !== null && (
          <span
            className="text-haze text-xs"
            title={file.wait_reason ?? undefined}
            data-testid="file-countdown"
          >
            {waitLabel(file.wait_reason)} {duration(countdown)}
          </span>
        )}
        {!terminal &&
          file.selected &&
          (file.state === "paused" ? (
            <Button className="px-2 py-0.5" onClick={() => run(() => api.fileAction(file.id, "resume"))}>
              Resume
            </Button>
          ) : (
            <Button className="px-2 py-0.5" onClick={() => run(() => api.fileAction(file.id, "pause"))}>
              Pause
            </Button>
          ))}
        {(file.state === "failed" || file.state === "offline") && (
          <Button className="px-2 py-0.5" onClick={() => run(() => api.fileAction(file.id, "retry"))}>
            Retry
          </Button>
        )}
      </div>
      {file.last_error && file.state !== "done" && (
        <div className="col-span-full text-flare text-xs">{file.last_error}</div>
      )}
    </li>
  );
}

function HostMark({ plugin }: { plugin: string }) {
  const { mark, color } = hostMark(plugin);
  return (
    <span
      className="inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded px-0.5 font-bold text-[9px] text-white leading-none"
      style={{ backgroundColor: color }}
      title={plugin}
      data-testid="file-host"
    >
      {mark}
    </span>
  );
}

export function waitLabel(reason: string | null): string {
  if (reason === "quota") return "Quota exceeded, retrying in";
  if (reason === "unavailable") return "Host busy, retrying in";
  return "retry in";
}

function archiveResults(pkg: PackageView): ArchiveResult[] {
  const a = pkg.post_detail?.archives ?? [];
  return a.filter((x): x is ArchiveResult => typeof x === "object" && x !== null);
}

/** One line about archive extraction: progress while it runs, the result or a clear error after. */
export function postStateText(pkg: PackageView, extract?: ExtractEvent): string | null {
  const state = pkg.post_state ?? "none";
  const results = archiveResults(pkg);
  const bad = results.filter((r) => r.state !== "extracted");
  switch (state) {
    case "none":
    case "skipped":
      return null;
    case "pending":
      return "Waiting to extract…";
    case "extracting": {
      if (!extract) return "Extracting…";
      const of = extract.total > 1 ? ` (${extract.index + 1} of ${extract.total})` : "";
      return `Extracting ${extract.archive}… ${extract.percent}%${of}`;
    }
    case "extracted": {
      const n = pkg.post_detail?.extracted ?? results.length;
      return `Extracted ${n} ${n === 1 ? "archive" : "archives"}`;
    }
    case "wrong_password":
      return `Wrong password: ${bad.find((r) => r.state === "wrong_password")?.detail ?? "no password matched"}`;
    case "corrupt":
      return `Archive corrupt or incomplete${bad[0] ? `: ${bad[0].name} (${bad[0].detail})` : ""}`;
    case "failed":
      return `Extraction failed${bad[0] ? `: ${bad[0].detail}` : pkg.post_detail?.error ? `: ${pkg.post_detail.error}` : ""}`;
  }
}

const IMPORT_TEXT: Record<string, string> = {
  none: "imports when downloaded",
  pending: "scanning for import…",
  needs_review: "needs review",
  importing: "importing…",
  imported: "imported",
  partial: "partly imported",
  failed: "import failed",
};

/** The package's *arr target and import state (the Queue's "target" column). */
export function TargetLine({ pkg, onReview }: { pkg: PackageView; onReview?: () => void }) {
  if (!pkg.target) return null;
  const state = pkg.import_state ?? "none";
  const s = pkg.import_summary;
  const color =
    state === "imported"
      ? "text-tide"
      : state === "failed" || state === "partial"
        ? "text-flare"
        : state === "needs_review"
          ? "text-haze"
          : "text-mist";
  const detail =
    state === "needs_review" && s?.reasons.length
      ? s.reasons.join("; ")
      : state === "failed" && s?.error
        ? s.error
        : state === "imported" && s
          ? `${s.imported} of ${s.files} file(s)`
          : null;
  return (
    <div
      className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm"
      data-testid="target-line"
      data-import-state={state}
    >
      <span className="text-mist">{pkg.target.app === "radarr" ? "Movie" : "Series"}:</span>
      <span className="text-foam" data-testid="target-title">
        {pkg.target.title ?? `#${pkg.target.id}`}
      </span>
      <span className={color} data-testid="import-state">
        {IMPORT_TEXT[state] ?? state}
      </span>
      {detail && <span className="w-full text-mist text-xs sm:w-auto">{detail}</span>}
      {["needs_review", "failed", "partial"].includes(state) && onReview && (
        <Button onClick={onReview}>Review</Button>
      )}
    </div>
  );
}

function PostStateLine({ pkg, extract, run }: { pkg: PackageView; extract?: ExtractEvent; run: Run }) {
  const [pw, setPw] = useState("");
  const text = postStateText(pkg, extract);
  if (!text) return null;
  const state = pkg.post_state ?? "none";
  const error = state === "wrong_password" || state === "corrupt" || state === "failed";
  const color = error ? "text-flare" : state === "extracted" ? "text-tide" : "text-buoy";
  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="post-state" data-post-state={state}>
      <p className={color}>{text}</p>
      {state === "wrong_password" && (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            const value = pw.trim();
            if (!value) return;
            run(() => api.extract(pkg.id, [value]), "Extracting again").then(() => setPw(""));
          }}
        >
          <label htmlFor={`pw-${pkg.id}`} className="sr-only">
            Archive password
          </label>
          <input
            id={`pw-${pkg.id}`}
            type="text"
            value={pw}
            onChange={(e) => setPw(e.target.value)}
            placeholder="Archive password"
            autoComplete="off"
            className="min-w-0 flex-1 rounded-md border border-rope bg-water px-2.5 py-1 text-foam text-sm focus:border-buoy focus:outline-none sm:max-w-xs"
          />
          <Button type="submit" disabled={!pw.trim()}>
            Try again
          </Button>
        </form>
      )}
      {(state === "corrupt" || state === "failed") && (
        <div>
          <Button onClick={() => run(() => api.extract(pkg.id), "Extracting again")}>Extract again</Button>
        </div>
      )}
    </div>
  );
}
