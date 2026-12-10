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
  import_state?: ImportState;
}

export interface LinkView {
  id: number;
  url: string;
  plugin: string | null;
  state: "pending" | "resolving" | "resolved" | "offline" | "failed";
  error: string | null;
}

export type PostState =
  | "none"
  | "pending"
  | "extracting"
  | "extracted"
  | "wrong_password"
  | "corrupt"
  | "failed"
  | "skipped";

export interface ArchiveResult {
  name: string;
  state: string;
  detail: string;
  file_count: number;
  password_used: boolean;
  nested: ArchiveResult[];
}

export interface PostDetail {
  total?: number;
  archives?: ArchiveResult[] | string[];
  extracted?: number;
  reason?: string;
  error?: string;
}

/** SSE `extract` event: progress of one archive set. */
export interface ExtractEvent {
  package_id: number;
  archive: string;
  index: number;
  total: number;
  percent: number;
}

export type ImportState =
  | "none"
  | "pending"
  | "needs_review"
  | "importing"
  | "imported"
  | "partial"
  | "failed";

export type ArrApp = "radarr" | "sonarr" | "lidarr";

export interface TargetRef {
  app: ArrApp;
  id: number;
  title: string | null;
  poster?: string | null;
  year?: number | null;
}

export interface ImportSummary {
  files: number;
  imported: number;
  failed: number;
  reasons: string[];
  error: string | null;
  needs_replace_confirmation: boolean;
  cleaned?: boolean | null;
}

/** A library or lookup item from GET /api/v1/targets/{app}/library|lookup. */
export interface TargetItem {
  app: ArrApp;
  id: number | null;
  title: string;
  year: number | null;
  tmdb_id?: number | null;
  tvdb_id?: number | null;
  in_library: boolean;
  has_file?: boolean;
  file?: {
    quality: string | null;
    languages: string[];
    size: number | null;
    relative_path: string | null;
  } | null;
  episode_files?: number | null;
  episodes?: number | null;
  poster?: string | null;
  path?: string | null;
  /** Lidarr: the target is an album. */
  artist?: string | null;
  artist_id?: number | null;
  mb_album_id?: string | null;
  mb_artist_id?: string | null;
  album_type?: string | null;
  tracks?: number | null;
  track_files?: number | null;
}

export interface ReviewEpisode {
  id: number;
  season: number;
  episode: number;
  absolute: number | null;
  title: string | null;
  has_file: boolean;
}

export interface ReviewFile {
  path: string;
  relative_path: string;
  size: number;
  quality_name: string | null;
  languages: { id: number; name: string }[];
  parsed_languages: string[];
  rejections: string[];
  excluded: boolean;
  exclude_reason: string | null;
  manual: boolean;
  state: string;
  parsed_movie?: { id: number | null; title: string | null; year: number | null } | null;
  episodes?: ReviewEpisode[];
  episode_source?: string | null;
  episode_guess?: string | null;
  /** Lidarr: the album tracks this file is, and how they were matched (tags, filename, arr, manual). */
  tracks?: ReviewTrack[];
  track_source?: string | null;
  track_guess?: string | null;
  imported_path?: string;
  error?: string;
}

export interface ReviewTrack {
  id: number;
  disc: number | null;
  number: number | null;
  title: string | null;
  has_file: boolean;
}

export interface ReviewPayload {
  package_id: number;
  name: string;
  import_state: ImportState;
  target: TargetRef | null;
  language: { id: number; name: string } | null;
  existing_file: { relative_path: string | null; quality: string | null; languages: string[] } | null;
  replace_existing: boolean;
  needs_replace_confirmation: boolean;
  files: ReviewFile[];
  series_episodes: ReviewEpisode[] | null;
  /** Lidarr: the tracks of the album's monitored release, those that already have a file, the release. */
  album_tracks?: ReviewTrack[] | null;
  existing_tracks?: (ReviewTrack & { file: string })[] | null;
  release?: { id: number; title: string | null; format: string | null; track_count: number | null } | null;
  problems: string[];
  command: { status: string; message: string | null } | null;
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
  post_state?: PostState;
  post_detail?: PostDetail;
  target?: TargetRef | null;
  import_state?: ImportState;
  import_summary?: ImportSummary | null;
  options?: Record<string, unknown>;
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
  hash?: string | null;
}

export type ErrorKind =
  | "offline"
  | "quota"
  | "unavailable"
  | "captcha"
  | "auth"
  | "unsupported"
  | "blocked"
  | "error";

export interface ResolvedLink {
  url: string;
  plugin: string | null;
  host_label?: string | null;
  folder?: boolean;
  online: boolean;
  error: string | null;
  error_kind?: ErrorKind | null;
  files: ResolvedFile[];
}

export interface ResolveResponse {
  urls: string[];
  links: ResolvedLink[];
  total_size: number;
  counts?: { links: number; files: number; online: number; offline: number; failed_links: number };
}

export interface HostView {
  name: string;
  label: string;
  domains: string[];
  capabilities: {
    folders: boolean;
    resume: boolean;
    needs_account: boolean;
    account: boolean;
    captcha: boolean;
  };
  credential_fields: string[];
  default_concurrency: number | null;
  stats: { success: number; failure: number; last_error: string | null; last_at: string | null };
  enabled: boolean;
  concurrency: number | null;
  has_credentials: boolean;
  credential_fields_set: string[];
  effective_concurrency: number;
}

export interface SystemInfo {
  version: string;
  commit: string;
  build_date: string;
  python: string;
  tools: Record<string, string | null>;
  arr: Record<string, { configured: boolean; reachable: boolean; version: string | null; error?: string }>;
  download_dir: { path: string; free_bytes: number | null };
  db?: { path: string; size_bytes: number | null };
}

export interface SettingValue<T> {
  value: T;
  locked: boolean;
}

/** GET /api/v1/settings: every UI setting with its effective value and whether env locks it. */
export interface SettingsView {
  max_concurrent: SettingValue<number>;
  max_per_host: SettingValue<number>;
  per_host_limits: SettingValue<Record<string, number>>;
  speed_limit: SettingValue<number>;
  max_attempts: SettingValue<number>;
  disk_margin_bytes: SettingValue<number>;
  default_language: SettingValue<string>;
  default_root_folder: SettingValue<string>;
  default_quality_profile: SettingValue<string>;
  default_root_folders?: SettingValue<Record<string, string>>;
  default_quality_profiles?: SettingValue<Record<string, string>>;
  archive_passwords: SettingValue<{ count: number }>;
  delete_archives: SettingValue<boolean>;
  auto_import: SettingValue<boolean>;
  cleanup_after_import: SettingValue<boolean>;
  radarr_url?: SettingValue<string>;
  radarr_api_key?: SettingValue<{ set: boolean }>;
  sonarr_url?: SettingValue<string>;
  sonarr_api_key?: SettingValue<{ set: boolean }>;
  lidarr_url?: SettingValue<string>;
  lidarr_api_key?: SettingValue<{ set: boolean }>;
}

export interface ServerInfo {
  auth: "none" | "basic" | "form";
  auth_username?: string | null;
  api_key_set: boolean;
  api_key_locked?: boolean;
  url_base: string;
  download_dir: string;
  log_level: string;
  config_dir: string;
  notifications?: { configured: boolean; on: string[]; quota_seconds: number };
  backups?: { dir: string; keep: number };
}

export interface BackupItem {
  name: string;
  date: string;
  size: number;
}

export interface TargetOptions {
  root_folders: { id: number; path: string }[];
  quality_profiles: { id: number; name: string }[];
  languages: { id: number; name: string }[];
  qualities?: { id: number; name: string }[];
  defaults: { root_folder: string | null; quality_profile: string | null; language: string | null };
  /** Lidarr only. */
  metadata_profiles?: { id: number; name: string }[];
}

export interface LogLine {
  ts: string;
  level: string;
  logger: string;
  message: string;
}

export type HistoryFilter = "all" | "imported" | "downloaded" | "failed";

export interface HistoryItem extends Omit<PackageView, "files" | "links"> {
  file_count: number;
  imported_at: string | null;
  import_files: { path: string; state: string; imported_path: string | null; error: string | null }[];
}
