import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "../components/icons";
import { Button, PageHeader, Panel, Skeleton } from "../components/ui";
import { api, apiUrl } from "../lib/api";
import { bytes } from "../lib/format";
import type { LogLine, SystemInfo } from "../lib/types";

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[8rem_minmax(0,1fr)] gap-4 border-rope border-b px-4 py-2.5 text-sm last:border-b-0 sm:grid-cols-[12rem_minmax(0,1fr)] sm:px-5">
      <dt className="text-mist">{label}</dt>
      <dd className="min-w-0 break-words text-foam">{children}</dd>
    </div>
  );
}

const LEVEL_CLASS: Record<string, string> = {
  ERROR: "text-flare",
  CRITICAL: "text-flare",
  WARNING: "text-buoy",
  INFO: "text-tide",
  DEBUG: "text-mist",
};

export function SystemPage() {
  const [info, setInfo] = useState<SystemInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .system()
      .then(setInfo)
      .catch((e: Error) => setError(e.message));
  }, []);

  return (
    <>
      <PageHeader title="System">
        <a
          href={apiUrl("api/docs")}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1.5 rounded-md border border-rope px-3 py-1.5 text-foam text-sm hover:border-mist hover:bg-hull-2"
        >
          API docs
          <Icon name="external" className="h-3.5 w-3.5" />
        </a>
      </PageHeader>
      {error && <p className="mb-6 text-flare">Couldn't load system info: {error}</p>}
      {!info && !error && (
        <div
          className="mb-8 flex flex-col gap-2 rounded-lg border border-rope bg-hull p-5"
          role="status"
          aria-label="Loading system info"
        >
          <Skeleton className="h-4 w-1/3" />
          <Skeleton className="h-4 w-1/2" />
          <Skeleton className="h-4 w-2/5" />
        </div>
      )}
      {info && (
        <div className="grid gap-x-6 lg:grid-cols-2">
          <Panel title="About">
            <dl>
              <Row label="Version">
                <span data-testid="system-version">{info.version}</span>
              </Row>
              <Row label="Commit">
                <span data-testid="system-commit" className="break-all">
                  {info.commit}
                </span>
              </Row>
              <Row label="Built">{info.build_date}</Row>
              <Row label="Python">{info.python}</Row>
            </dl>
          </Panel>
          <Panel title="Storage">
            <dl>
              <Row label="Download folder">
                <span className="break-all">{info.download_dir.path}</span>
              </Row>
              <Row label="Free space">
                <span data-testid="disk-free">{bytes(info.download_dir.free_bytes)}</span>
              </Row>
              <Row label="Database">
                <span className="break-all">{info.db?.path ?? "?"}</span>
              </Row>
              <Row label="Database size">
                <span data-testid="db-size">{bytes(info.db?.size_bytes ?? null)}</span>
              </Row>
            </dl>
          </Panel>
          <Panel title="Tools">
            <dl>
              {Object.entries(info.tools).map(([k, v]) => (
                <Row key={k} label={k}>
                  {v ?? <span className="text-mist">not installed</span>}
                </Row>
              ))}
            </dl>
          </Panel>
          <Panel title="Apps">
            <dl>
              {Object.entries(info.arr).map(([app, s]) => (
                <Row key={app} label={app[0]?.toUpperCase() + app.slice(1)}>
                  {!s.configured ? (
                    <span className="text-mist">Not configured</span>
                  ) : s.reachable ? (
                    <span className="text-tide">Connected, version {s.version}</span>
                  ) : (
                    <span className="text-flare">Unreachable{s.error ? `: ${s.error}` : ""}</span>
                  )}
                </Row>
              ))}
            </dl>
          </Panel>
        </div>
      )}
      <Logs />
    </>
  );
}

function Logs() {
  const [lines, setLines] = useState<LogLine[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [follow, setFollow] = useState(true);
  const box = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      setLines((await api.logs(200)).items);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
    if (!follow) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load, follow]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: scroll when new lines arrive
  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines, follow]);

  return (
    <Panel
      title="Recent logs"
      description="The last 200 lines from this run, newest at the bottom."
      actions={
        <div className="flex gap-2">
          <Button onClick={() => setFollow(!follow)} aria-pressed={follow}>
            {follow ? "Pause" : "Follow"}
          </Button>
          <Button icon="retry" onClick={load}>
            Refresh
          </Button>
        </div>
      }
    >
      {error && <p className="px-5 py-3 text-flare text-sm">Couldn't load the logs: {error}</p>}
      <div
        ref={box}
        className="max-h-[28rem] overflow-auto px-4 py-3 text-xs leading-relaxed sm:px-5"
        data-testid="logs"
        role="log"
        aria-label="Recent logs"
        // biome-ignore lint/a11y/noNoninteractiveTabindex: lets keyboard users scroll the log
        tabIndex={0}
      >
        {lines === null && !error && <Skeleton className="h-24 w-full" />}
        {lines?.length === 0 && <p className="text-mist">Nothing logged yet.</p>}
        {lines?.map((l) => (
          <div
            key={`${l.ts}-${l.logger}-${l.message}`}
            className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 font-[ui-monospace,monospace] sm:grid-cols-[auto_4.5rem_minmax(0,1fr)]"
          >
            <span className="text-mist">{l.ts.slice(11, 19)}</span>
            <span className={`hidden sm:block ${LEVEL_CLASS[l.level] ?? "text-mist"}`}>{l.level}</span>
            <span className="break-words text-foam">
              <span className="text-mist">{l.logger.replace(/^ferryarr\.?/, "") || "app"}: </span>
              {l.message}
            </span>
          </div>
        ))}
      </div>
    </Panel>
  );
}
