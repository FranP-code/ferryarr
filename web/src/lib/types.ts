export type FileState =
  | "queued"
  | "resolving"
  | "downloading"
  | "paused"
  | "waiting"
  | "done"
  | "failed"
  | "offline";

export type PackageStatus = "queued" | "resolving" | "downloading" | "paused" | "waiting" | "done" | "failed";

export interface FileView {
  id: number;
  package_id: number;
  name: string;
  rel_path: string;
  url: string;
  plugin: string;
  host: string;
  size: number | null;
  bytes_done: number;
  speed: number;
  eta: number | null;
  state: FileState;
  selected: boolean;
  attempts: number;
  retry_after: string | null;
  retry_in: number | null;
  wait_reason: string | null;
  last_error: string | null;
  range_restarts: number;
}

export interface LinkView {
  id: number;
  url: string;
  plugin: string | null;
  state: "pending" | "resolving" | "resolved" | "offline" | "failed";
  error: string | null;
}

export interface PackageView {
  id: number;
  name: string;
  dir: string;
  priority: number;
  paused: boolean;
  status: PackageStatus;
  error: string | null;
  size: number;
  bytes_done: number;
  speed: number;
  eta: number | null;
  counts: Partial<Record<FileState, number>>;
  links: LinkView[];
  files: FileView[];
  created_at: string;
  finished_at: string | null;
}

export interface QueueState {
  paused: boolean;
  reason: string | null;
  running: number;
  max_concurrent: number;
  speed_limit: number;
  speed: number;
}

export interface ProgressEvent {
  id: number;
  package_id: number;
  bytes_done: number;
  size: number | null;
  speed: number;
  eta: number | null;
}

export interface ResolvedFile {
  key: string;
  name: string;
  rel_path: string;
  size: number | null;
  host: string;
  online: boolean;
  error: string | null;
  supports_range: boolean;
}

export interface ResolvedLink {
  url: string;
  plugin: string | null;
  online: boolean;
  error: string | null;
  files: ResolvedFile[];
}

export interface ResolveResponse {
  urls: string[];
  links: ResolvedLink[];
  total_size: number;
}

export interface SystemInfo {
  version: string;
  commit: string;
  build_date: string;
  python: string;
  tools: Record<string, string | null>;
  arr: Record<string, { configured: boolean; reachable: boolean; version: string | null; error?: string }>;
  download_dir: { path: string; free_bytes: number | null };
}
