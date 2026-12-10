import { useState } from "react";
import { useToast } from "../components/Toasts";
import { Button, PageHeader, StateLabel, Waterline } from "../components/ui";
import { api } from "../lib/api";
import { bytes, duration, percent, speed } from "../lib/format";
import { type QueueStore, useCountdown } from "../lib/store";
import type { FileView, PackageView } from "../lib/types";

export function QueuePage({
  queue,
  onAdd,
}: {
  queue: QueueStore & { reload: () => Promise<void> };
  onAdd: () => void;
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
}: {
  pkg: PackageView;
  first: boolean;
  last: boolean;
  run: Run;
  onMove: (delta: number) => void;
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
          className="truncate text-foam"
          title={file.rel_path ? `${file.rel_path}/${file.name}` : file.name}
        >
          {file.rel_path && <span className="text-mist">{file.rel_path}/</span>}
          {file.name}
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
          <span className="text-haze text-xs" title={file.wait_reason ?? undefined}>
            retry in {duration(countdown)}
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
