import { useEffect, useReducer, useRef, useState } from "react";
import { api, apiUrl } from "./api";
import type { ExtractEvent, FileView, PackageView, ProgressEvent, QueueState } from "./types";

export interface QueueStore {
  packages: PackageView[];
  queue: QueueState | null;
  connected: boolean;
  loaded: boolean;
  /** Live extraction progress per package id (from SSE `extract` events). */
  extract?: Record<number, ExtractEvent>;
}

type Action =
  | { type: "load"; packages: PackageView[]; queue: QueueState }
  | { type: "package"; pkg: PackageView }
  | { type: "removed"; id: number }
  | { type: "file"; file: FileView }
  | { type: "progress"; p: ProgressEvent }
  | { type: "extract"; e: ExtractEvent }
  | { type: "queue"; queue: QueueState }
  | { type: "order"; ids: number[] }
  | { type: "connected"; value: boolean };

function sortPackages(list: PackageView[]): PackageView[] {
  return [...list].sort((a, b) => a.priority - b.priority || a.id - b.id);
}

function totals(pkg: PackageView): PackageView {
  const selected = pkg.files.filter((f) => f.selected);
  const size = selected.reduce((n, f) => n + (f.size ?? 0), 0);
  const done = selected.reduce((n, f) => n + Math.min(f.bytes_done, f.size ?? f.bytes_done), 0);
  const sp = selected.reduce((n, f) => n + (f.state === "downloading" ? f.speed : 0), 0);
  return { ...pkg, size, bytes_done: done, speed: sp, eta: sp > 0 ? Math.round((size - done) / sp) : null };
}

export function reducer(state: QueueStore, action: Action): QueueStore {
  switch (action.type) {
    case "load":
      return { ...state, packages: sortPackages(action.packages), queue: action.queue, loaded: true };
    case "package": {
      const exists = state.packages.some((p) => p.id === action.pkg.id);
      const packages = exists
        ? state.packages.map((p) => (p.id === action.pkg.id ? action.pkg : p))
        : [...state.packages, action.pkg];
      return { ...state, packages: sortPackages(packages) };
    }
    case "removed":
      return { ...state, packages: state.packages.filter((p) => p.id !== action.id) };
    case "file":
      return {
        ...state,
        packages: state.packages.map((p) => {
          if (p.id !== action.file.package_id) return p;
          const has = p.files.some((f) => f.id === action.file.id);
          const files = has
            ? p.files.map((f) => (f.id === action.file.id ? action.file : f))
            : [...p.files, action.file];
          return totals({ ...p, files });
        }),
      };
    case "progress":
      return {
        ...state,
        packages: state.packages.map((p) => {
          if (p.id !== action.p.package_id) return p;
          const files = p.files.map((f) =>
            f.id === action.p.id
              ? { ...f, bytes_done: action.p.bytes_done, speed: action.p.speed, eta: action.p.eta }
              : f,
          );
          return totals({ ...p, files });
        }),
      };
    case "extract":
      return { ...state, extract: { ...state.extract, [action.e.package_id]: action.e } };
    case "queue":
      return { ...state, queue: action.queue };
    case "order": {
      const rank = new Map(action.ids.map((id, i) => [id, i + 1]));
      return {
        ...state,
        packages: sortPackages(state.packages.map((p) => ({ ...p, priority: rank.get(p.id) ?? p.priority }))),
      };
    }
    case "connected":
      return { ...state, connected: action.value };
  }
}

const initial: QueueStore = { packages: [], queue: null, connected: false, loaded: false };

/** Reconnect delay after `attempt` consecutive failures: 1 s, 2 s, 4 s … capped at 30 s. */
export function backoffDelay(attempt: number): number {
  return Math.min(30_000, 1000 * 2 ** Math.max(0, attempt));
}

/** Packages + queue state, loaded once and then kept live over SSE (reconnecting with backoff). */
export function useQueue(): QueueStore & { reload: () => Promise<void>; everConnected: boolean } {
  const [state, dispatch] = useReducer(reducer, initial);
  const [everConnected, setEverConnected] = useState(false);
  const reloadRef = useRef<() => Promise<void>>(async () => {});

  useEffect(() => {
    let cancelled = false;
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;

    const reload = async () => {
      try {
        const data = await api.packages();
        if (!cancelled) dispatch({ type: "load", packages: data.items, queue: data.queue });
      } catch {
        // shown as disconnected
      }
    };
    reloadRef.current = reload;
    reload();

    const connect = () => {
      if (cancelled) return;
      const source = new EventSource(apiUrl("api/v1/events"));
      es = source;
      const on = <T>(name: string, fn: (data: T) => void) =>
        source.addEventListener(name, (ev) => fn(JSON.parse((ev as MessageEvent).data) as T));
      source.onopen = () => {
        attempt = 0;
        dispatch({ type: "connected", value: true });
        setEverConnected(true);
        reload(); // catch up on anything missed while disconnected
      };
      source.onerror = () => {
        dispatch({ type: "connected", value: false });
        source.close();
        if (es === source) es = null;
        clearTimeout(timer);
        timer = setTimeout(connect, backoffDelay(attempt++));
      };
      on<{ queue: QueueState }>("hello", (d) => dispatch({ type: "queue", queue: d.queue }));
      on<PackageView>("package", (pkg) => dispatch({ type: "package", pkg }));
      on<{ id: number }>("package_removed", (d) => dispatch({ type: "removed", id: d.id }));
      on<FileView>("file", (file) => dispatch({ type: "file", file }));
      on<ProgressEvent>("progress", (p) => dispatch({ type: "progress", p }));
      on<ExtractEvent>("extract", (e) => dispatch({ type: "extract", e }));
      on<QueueState>("queue", (queue) => dispatch({ type: "queue", queue }));
      on<{ ids: number[] }>("order", (d) => dispatch({ type: "order", ids: d.ids }));
    };
    connect();
    return () => {
      cancelled = true;
      clearTimeout(timer);
      es?.close();
    };
  }, []);

  return { ...state, everConnected, reload: () => reloadRef.current() };
}

/** The live download speed: the sum over files downloading right now. */
export function liveSpeed(packages: PackageView[]): number {
  let n = 0;
  for (const p of packages)
    for (const f of p.files) if (f.state === "downloading" && f.selected) n += f.speed;
  return n;
}

/** The last `size` one-second samples of `value`, oldest first (for the tide gauge). */
export function useSamples(value: number, size = 48): number[] {
  const latest = useRef(value);
  latest.current = value;
  const [samples, setSamples] = useState<number[]>(() => Array(size).fill(0));
  useEffect(() => {
    const t = setInterval(() => setSamples((s) => [...s.slice(1 - size), latest.current]), 1000);
    return () => clearInterval(t);
  }, [size]);
  return samples;
}

/** Seconds left until an ISO timestamp, ticking every second. */
export function useCountdown(iso: string | null): number | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!iso) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [iso]);
  if (!iso) return null;
  return Math.max(0, (new Date(iso).getTime() - now) / 1000);
}
