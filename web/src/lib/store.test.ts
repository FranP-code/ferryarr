import { describe, expect, it } from "vitest";
import { type QueueStore, reducer } from "./store";
import type { FileView, PackageView } from "./types";

const file = (over: Partial<FileView> = {}): FileView => ({
  id: 1,
  package_id: 1,
  name: "a.bin",
  rel_path: "",
  url: "http://x/a.bin",
  plugin: "http",
  host: "x",
  size: 1000,
  bytes_done: 0,
  speed: 0,
  eta: null,
  state: "queued",
  selected: true,
  attempts: 0,
  retry_after: null,
  retry_in: null,
  wait_reason: null,
  last_error: null,
  range_restarts: 0,
  ...over,
});

const pkg = (over: Partial<PackageView> = {}): PackageView => ({
  id: 1,
  name: "P",
  dir: "1-p",
  priority: 1,
  paused: false,
  status: "queued",
  error: null,
  size: 1000,
  bytes_done: 0,
  speed: 0,
  eta: null,
  counts: {},
  links: [],
  files: [file()],
  created_at: "",
  finished_at: null,
  ...over,
});

const base: QueueStore = { packages: [], queue: null, connected: true, loaded: true };

describe("queue reducer", () => {
  it("adds, updates and sorts packages by priority", () => {
    let s = reducer(base, { type: "package", pkg: pkg({ id: 2, priority: 2 }) });
    s = reducer(s, { type: "package", pkg: pkg({ id: 1, priority: 1 }) });
    expect(s.packages.map((p) => p.id)).toEqual([1, 2]);
    s = reducer(s, { type: "order", ids: [2, 1] });
    expect(s.packages.map((p) => p.id)).toEqual([2, 1]);
    s = reducer(s, { type: "removed", id: 2 });
    expect(s.packages.map((p) => p.id)).toEqual([1]);
  });

  it("applies progress events and recomputes package totals", () => {
    let s = reducer(base, { type: "package", pkg: pkg() });
    s = reducer(s, { type: "file", file: file({ state: "downloading" }) });
    s = reducer(s, {
      type: "progress",
      p: { id: 1, package_id: 1, bytes_done: 400, size: 1000, speed: 100, eta: 6 },
    });
    const p = s.packages[0];
    expect(p?.files[0]?.bytes_done).toBe(400);
    expect(p?.bytes_done).toBe(400);
    expect(p?.speed).toBe(100);
    expect(p?.eta).toBe(6);
  });

  it("ignores events for unknown packages", () => {
    const s = reducer(base, {
      type: "progress",
      p: { id: 9, package_id: 9, bytes_done: 1, size: 1, speed: 1, eta: 0 },
    });
    expect(s.packages).toEqual([]);
  });

  it("keeps the latest extraction progress per package", () => {
    let s = reducer(base, { type: "package", pkg: pkg({ post_state: "extracting" }) });
    s = reducer(s, {
      type: "extract",
      e: { package_id: 1, archive: "a.part1.rar", index: 0, total: 2, percent: 10 },
    });
    s = reducer(s, {
      type: "extract",
      e: { package_id: 1, archive: "a.part1.rar", index: 0, total: 2, percent: 42 },
    });
    s = reducer(s, {
      type: "extract",
      e: { package_id: 2, archive: "b.7z", index: 0, total: 1, percent: 5 },
    });
    expect(s.extract?.[1]?.percent).toBe(42);
    expect(s.extract?.[2]?.archive).toBe("b.7z");
  });
});
