import { type DragEvent, type KeyboardEvent, useState } from "react";
import { hostMark } from "../components/HostBadge";
import { Icon } from "../components/icons";
import { Poster } from "../components/Poster";
import { useToast } from "../components/Toasts";
import {
  Button,
  EmptyState,
  PageHeader,
  SkeletonRows,
  StateLabel,
  StatusChip,
  Waterline,
} from "../components/ui";
import { api } from "../lib/api";
import { bytes, duration, percent, speed } from "../lib/format";
import { liveSpeed, type QueueStore, useCountdown } from "../lib/store";
import type { ArchiveResult, ExtractEvent, FileView, PackageView } from "../lib/types";

/** The new id order after moving `id` to index `to` (clamped). */
export function moveTo(ids: number[], id: number, to: number): number[] {
  const rest = ids.filter((x) => x !== id);
  const at = Math.max(0, Math.min(rest.length, to));
  return [...rest.slice(0, at), id, ...rest.slice(at)];
}

/** True when the package has nothing left to do in the queue. */
export function isFinished(p: PackageView): boolean {
  return p.status === "done" || p.status === "failed";
}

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
  const [dragId, setDragId] = useState<number | null>(null);
  const [dropAt, setDropAt] = useState<number | null>(null);
  const ids = queue.packages.map((p) => p.id);
  const current = q?.speed || liveSpeed(queue.packages);

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    try {
      await fn();
      if (ok) toast(ok);
    } catch (e) {
      toast((e as Error).message, "error");
    }
  };

  const reorder = (id: number, to: number) => {
    const next = moveTo(ids, id, to);
    if (next.join() === ids.join()) return;
    run(() => api.reorder(next));
  };

  const onDrop = (index: number) => (e: DragEvent) => {
    e.preventDefault();
    if (dragId !== null) {
      const from = ids.indexOf(dragId);
      reorder(dragId, from < index ? index - 1 : index);
    }
    setDragId(null);
    setDropAt(null);
  };

  return (
    <>
      <PageHeader title="Queue">
        {q && (
          <span className="text-mist text-sm" data-testid="queue-summary">
            {q.running} of {q.max_concurrent} running
            {current > 0 ? `, ${speed(current)}` : ""}
            {q.speed_limit > 0 ? ` (limit ${speed(q.speed_limit)})` : ""}
          </span>
        )}
        {q?.paused ? (
          <Button
            variant="primary"
            icon="play"
            onClick={() => run(() => api.queue("resume"), "Queue resumed")}
          >
            Resume queue
          </Button>
        ) : (
          <Button icon="pause" onClick={() => run(() => api.queue("pause"), "Queue paused")}>
            Pause queue
          </Button>
        )}
      </PageHeader>

      {q?.paused && (
        <p className="mb-5 rounded-md border border-haze/40 bg-hull px-4 py-3 text-sm" role="status">
          The queue is paused{q.reason ? `: ${q.reason}` : ""}. Nothing new starts until you resume it.
        </p>
      )}

      {!queue.loaded && <SkeletonRows rows={3} label="Loading the queue" />}

      {queue.loaded && queue.packages.length === 0 && (
        <EmptyState
          title="Nothing in the queue"
          testId="queue-empty"
          action={
            <Button variant="primary" icon="add" onClick={onAdd}>
              Add links
            </Button>
          }
        >
          Paste file-host links and ferryarr downloads them here, then hands them to Radarr or Sonarr.
        </EmptyState>
      )}

      <ol className="flex flex-col gap-3" aria-label="Packages">
        {queue.packages.map((p, i) => (
          <PackageRow
            key={p.id}
            pkg={p}
            index={i}
            count={queue.packages.length}
            run={run}
            onMoveTo={(to) => reorder(p.id, to)}
            extract={queue.extract?.[p.id]}
            onReview={onReview}
            dragging={dragId === p.id}
            dropBefore={dropAt === i && dragId !== null && dragId !== p.id}
            onDragStart={() => setDragId(p.id)}
            onDragEnd={() => {
              setDragId(null);
              setDropAt(null);
            }}
            onDragOver={(e) => {
              if (dragId === null) return;
              e.preventDefault();
              const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
              setDropAt(e.clientY > rect.top + rect.height / 2 ? i + 1 : i);
            }}
            onDrop={onDrop(dropAt ?? i)}
          />
        ))}
        {dragId !== null && (
          <li
            aria-hidden="true"
            className={`h-10 rounded-lg border border-dashed ${dropAt === queue.packages.length ? "border-buoy" : "border-transparent"}`}
            onDragOver={(e) => {
              e.preventDefault();
              setDropAt(queue.packages.length);
            }}
            onDrop={onDrop(queue.packages.length)}
          />
        )}
      </ol>
    </>
  );
}

type Run = (fn: () => Promise<unknown>, ok?: string) => Promise<void>;

function PackageRow({
  pkg,
  index,
  count,
  run,
  onMoveTo,
  extract,
  onReview,
  dragging,
  dropBefore,
  onDragStart,
  onDragEnd,
  onDragOver,
  onDrop,
}: {
  pkg: PackageView;
  index: number;
  count: number;
  run: Run;
  onMoveTo: (to: number) => void;
  extract?: ExtractEvent;
  onReview?: () => void;
  dragging: boolean;
  dropBefore: boolean;
  onDragStart: () => void;
  onDragEnd: () => void;
  onDragOver: (e: DragEvent) => void;
  onDrop: (e: DragEvent) => void;
}) {
  const [open, setOpen] = useState(() => !isFinished(pkg));
  const [confirming, setConfirming] = useState(false);
  const [handleArmed, setHandleArmed] = useState(false);
  const selected = pkg.files.filter((f) => f.selected);
  const done = selected.filter((f) => f.state === "done").length;
  const pct = percent(pkg.bytes_done, pkg.size);
  const finished = isFinished(pkg);
  const brokenLinks = pkg.links.filter((l) => l.state === "failed" || l.state === "offline");
  const failedFiles = selected.filter((f) => f.state === "failed" || f.state === "offline").length;

  const onHandleKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowUp" && index > 0) {
      e.preventDefault();
      onMoveTo(index - 1);
    } else if (e.key === "ArrowDown" && index < count - 1) {
      e.preventDefault();
      onMoveTo(index + 1);
    }
  };

  return (
    <li
      className={`relative rounded-lg border bg-hull transition-opacity ${dragging ? "border-buoy opacity-50" : "border-rope"}`}
      data-testid="package"
      data-package-id={pkg.id}
      data-status={pkg.status}
      draggable={handleArmed}
      onDragStart={(e) => {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", String(pkg.id));
        onDragStart();
      }}
      onDragEnd={() => {
        setHandleArmed(false);
        onDragEnd();
      }}
      onDragOver={onDragOver}
      onDrop={onDrop}
    >
      {dropBefore && (
        <span
          aria-hidden="true"
          className="-top-2 absolute inset-x-2 h-0.5 rounded bg-buoy"
          data-testid="drop-marker"
        />
      )}
      <div className="flex gap-3 px-3 pt-3 pb-3 sm:gap-4 sm:px-4">
        <button
          type="button"
          className="-ml-1 hidden cursor-grab self-start rounded p-1 text-mist hover:text-foam active:cursor-grabbing sm:block"
          aria-label={`Reorder ${pkg.name} (drag, or use the arrow keys)`}
          title="Drag to reorder"
          data-testid="drag-handle"
          onMouseDown={() => setHandleArmed(true)}
          onMouseUp={() => setHandleArmed(false)}
          onKeyDown={onHandleKey}
        >
          <Icon name="grip" />
        </button>
        {pkg.target && (
          <Poster
            src={pkg.target.poster}
            title={pkg.target.title ?? ""}
            app={pkg.target.app}
            className="hidden h-[4.5rem] w-12 sm:flex"
          />
        )}
        <div className="flex min-w-0 flex-1 flex-col gap-2.5">
          <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
            <button
              type="button"
              onClick={() => setOpen(!open)}
              aria-expanded={open}
              className="flex min-w-0 flex-1 basis-60 items-start gap-2 rounded text-left"
            >
              <Icon
                name="chevron"
                className={`mt-1.5 h-3.5 w-3.5 text-mist transition-transform ${open ? "rotate-90" : ""}`}
              />
              <span className="min-w-0">
                <span
                  className="condensed block break-words font-semibold text-foam text-lg leading-snug"
                  data-testid="package-name"
                >
                  {pkg.name}
                </span>
                <span className="block text-mist text-sm" data-testid="package-progress">
                  {done} of {selected.length || "?"} files, {bytes(pkg.bytes_done)} of {bytes(pkg.size)}
                  {pkg.speed > 0 && `, ${speed(pkg.speed)}`}
                  {pkg.eta !== null && pkg.speed > 0 && `, ${duration(pkg.eta)} left`}
                </span>
              </span>
            </button>
            <div className="flex flex-wrap items-center gap-2">
              <span data-testid="package-status">
                <StatusChip state={pkg.status} />
              </span>
              <div className="flex flex-wrap gap-1.5">
                {!finished &&
                  (pkg.paused ? (
                    <Button
                      variant="primary"
                      icon="play"
                      onClick={() => run(() => api.packageAction(pkg.id, "resume"), "Package resumed")}
                    >
                      Resume
                    </Button>
                  ) : (
                    <Button
                      icon="pause"
                      onClick={() => run(() => api.packageAction(pkg.id, "pause"), "Package paused")}
                    >
                      Pause
                    </Button>
                  ))}
                {(pkg.status === "failed" ||
                  brokenLinks.length > 0 ||
                  failedFiles > 0 ||
                  pkg.counts.waiting) && (
                  <Button
                    icon="retry"
                    onClick={() => run(() => api.packageAction(pkg.id, "retry"), "Retrying")}
                  >
                    Retry
                  </Button>
                )}
                <PriorityMenu pkgName={pkg.name} index={index} count={count} onMoveTo={onMoveTo} />
                <Button
                  variant="danger"
                  icon="trash"
                  onClick={() => setConfirming(!confirming)}
                  aria-expanded={confirming}
                >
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
              <Button variant="ghost" onClick={() => setConfirming(false)}>
                Cancel
              </Button>
            </div>
          )}
        </div>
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

/** Set a package's place in the queue: top, up, down, bottom. */
function PriorityMenu({
  pkgName,
  index,
  count,
  onMoveTo,
}: {
  pkgName: string;
  index: number;
  count: number;
  onMoveTo: (to: number) => void;
}) {
  return (
    <label className="relative inline-flex items-center">
      <span className="sr-only">Priority of {pkgName}</span>
      <select
        className="field w-[4.75rem] cursor-pointer py-1.5"
        value=""
        disabled={count < 2}
        data-testid="priority"
        onChange={(e) => {
          const v = e.target.value;
          if (v === "top") onMoveTo(0);
          else if (v === "up") onMoveTo(index - 1);
          else if (v === "down") onMoveTo(index + 1);
          else if (v === "bottom") onMoveTo(count - 1);
        }}
      >
        <option value="" disabled>
          #{index + 1}
        </option>
        <option value="top" disabled={index === 0}>
          Move to top
        </option>
        <option value="up" disabled={index === 0}>
          Move up
        </option>
        <option value="down" disabled={index === count - 1}>
          Move down
        </option>
        <option value="bottom" disabled={index === count - 1}>
          Move to bottom
        </option>
      </select>
    </label>
  );
}

function FileRow({ file, run }: { file: FileView; run: Run }) {
  const countdown = useCountdown(file.state === "waiting" ? file.retry_after : null);
  const pct = percent(file.bytes_done, file.size);
  const terminal = ["done", "failed", "offline"].includes(file.state);
  return (
    <li
      className={`grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 border-rope/60 border-b px-4 py-2.5 text-sm last:border-b-0 sm:grid-cols-[minmax(0,1fr)_8rem_8.5rem_minmax(9rem,auto)] sm:px-5 ${file.selected ? "" : "opacity-50"}`}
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
        <div className="mt-1.5 flex items-center gap-3 sm:hidden">
          <div className="flex-1">
            <Waterline value={pct} state={file.state} moving={file.state === "downloading"} />
          </div>
          <span className="text-mist text-xs">{bytes(file.size)}</span>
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
      <div className="flex flex-wrap items-center justify-end gap-2">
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
            <Button
              className="px-2 py-0.5"
              aria-label={`Resume ${file.name}`}
              onClick={() => run(() => api.fileAction(file.id, "resume"))}
            >
              Resume
            </Button>
          ) : (
            <Button
              className="px-2 py-0.5"
              aria-label={`Pause ${file.name}`}
              onClick={() => run(() => api.fileAction(file.id, "pause"))}
            >
              Pause
            </Button>
          ))}
        {(file.state === "failed" || file.state === "offline") && (
          <Button
            className="px-2 py-0.5"
            aria-label={`Retry ${file.name}`}
            onClick={() => run(() => api.fileAction(file.id, "retry"), "Retrying")}
          >
            Retry
          </Button>
        )}
      </div>
      {file.last_error && file.state !== "done" && (
        <div className="col-span-full text-flare text-xs" data-testid="file-error">
          {file.last_error}
          {file.attempts > 0 && <span className="text-mist"> (attempt {file.attempts})</span>}
        </div>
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

export const IMPORT_TEXT: Record<string, string> = {
  none: "imports when downloaded",
  pending: "scanning for import…",
  needs_review: "needs review",
  importing: "importing…",
  imported: "imported",
  partial: "partly imported",
  failed: "import failed",
};

/** The package's *arr target and import state (the Queue's "target" line). */
export function TargetLine({ pkg, onReview }: { pkg: PackageView; onReview?: () => void }) {
  if (!pkg.target) return null;
  const state = pkg.import_state ?? "none";
  const s = pkg.import_summary;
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
      <Icon name={pkg.target.app === "radarr" ? "film" : "tv"} className="h-3.5 w-3.5 text-mist" />
      <span className="sr-only">{pkg.target.app === "radarr" ? "Movie" : "Series"}:</span>
      <span className="text-foam" data-testid="target-title">
        {pkg.target.title ?? `#${pkg.target.id}`}
      </span>
      <span data-testid="import-state">
        <StatusChip state={state === "none" ? "queued" : state} label={IMPORT_TEXT[state] ?? state} />
      </span>
      {detail && <span className="w-full text-mist text-xs sm:w-auto">{detail}</span>}
      {["needs_review", "failed", "partial"].includes(state) && onReview && (
        <Button className="py-0.5" onClick={onReview}>
          Review
        </Button>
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
            className="field flex-1 sm:max-w-xs"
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
