import type {
  ArrApp,
  BackupItem,
  HistoryFilter,
  HistoryItem,
  HostView,
  LogLine,
  PackageView,
  QueueState,
  ResolveResponse,
  ReviewPayload,
  ServerInfo,
  SettingsView,
  SystemInfo,
  TargetItem,
  TargetOptions,
} from "./types";

export interface ReviewFilePatch {
  path: string;
  excluded?: boolean;
  episode_ids?: number[];
  track_ids?: number[];
  language?: string;
  quality?: string;
}

/** Resolve API paths against <base href> so the app works under FERRYARR_URL_BASE. */
export function apiUrl(path: string): string {
  return new URL(path.replace(/^\//, ""), document.baseURI).toString();
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401 && !path.startsWith("api/v1/settings/api_key")) {
    // The session expired (form auth): reload into the login page, coming back here afterwards.
    onUnauthorized();
  }
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      const detail = data?.detail;
      message = typeof detail === "string" ? detail : (detail?.message ?? message);
    } catch {
      // not JSON
    }
    throw new ApiError(res.status, message);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** Reload so the server's auth (login page or Basic prompt) takes over. Once per page. */
let reloading = false;
export function onUnauthorized(): void {
  if (reloading || typeof window === "undefined" || import.meta.env?.MODE === "test") return;
  reloading = true;
  window.location.reload();
}

export const api = {
  packages: () => request<{ items: PackageView[]; queue: QueueState }>("GET", "api/v1/packages"),
  createPackage: (body: {
    name?: string;
    links: string[];
    excluded?: Record<string, string[]>;
    start?: boolean;
    options?: {
      passwords?: string[];
      delete_archives?: boolean;
      language?: string;
      auto_import?: boolean;
    };
    target?: { app: ArrApp; id: number };
  }) => request<PackageView>("POST", "api/v1/packages", body),
  library: (app: ArrApp, q = "", refresh = false) =>
    request<{ items: TargetItem[] }>(
      "GET",
      `api/v1/targets/${app}/library?q=${encodeURIComponent(q)}${refresh ? "&refresh=true" : ""}`,
    ),
  lookup: (app: ArrApp, term: string) =>
    request<{ items: TargetItem[] }>("GET", `api/v1/targets/${app}/lookup?term=${encodeURIComponent(term)}`),
  targetOptions: (app: ArrApp) => request<TargetOptions>("GET", `api/v1/targets/${app}/options`),
  addTarget: (
    app: ArrApp,
    body: {
      tmdb_id?: number;
      tvdb_id?: number;
      mb_album_id?: string;
      root_folder?: string;
      quality_profile?: string | number;
      metadata_profile?: string | number;
    },
  ) => request<{ added: boolean; item: TargetItem }>("POST", `api/v1/targets/${app}`, body),
  setTarget: (id: number, target: { app: ArrApp; id: number } | null) =>
    request<PackageView>("PUT", `api/v1/packages/${id}/target`, target ?? { app: null }),
  reviewList: () => request<{ items: PackageView[] }>("GET", "api/v1/review"),
  review: (id: number) => request<ReviewPayload>("GET", `api/v1/packages/${id}/review`),
  patchReview: (id: number, body: { files?: ReviewFilePatch[]; replace_existing?: boolean }) =>
    request<ReviewPayload>("PATCH", `api/v1/packages/${id}/review`, body),
  importPackage: (id: number, replaceExisting?: boolean) =>
    request<PackageView>(
      "POST",
      `api/v1/packages/${id}/import`,
      replaceExisting === undefined ? undefined : { replace_existing: replaceExisting },
    ),
  rescan: (id: number) => request<PackageView>("POST", `api/v1/packages/${id}/rescan`),
  extract: (id: number, passwords?: string[]) =>
    request<PackageView>(
      "POST",
      `api/v1/packages/${id}/extract`,
      passwords?.length ? { passwords } : undefined,
    ),
  hosts: () => request<{ items: HostView[] }>("GET", "api/v1/hosts"),
  patchHost: (
    name: string,
    body: {
      enabled?: boolean;
      concurrency?: number | null;
      credentials?: Record<string, string | null> | null;
    },
  ) => request<HostView>("PATCH", `api/v1/hosts/${encodeURIComponent(name)}`, body),
  settings: () => request<SettingsView>("GET", "api/v1/settings"),
  patchSettings: (patch: Record<string, unknown>) => request<SettingsView>("PATCH", "api/v1/settings", patch),
  passwords: () => request<{ items: string[] }>("GET", "api/v1/settings/archive_passwords"),
  server: () => request<ServerInfo>("GET", "api/v1/settings/server"),
  testArr: (app: string, body: { url?: string; api_key?: string }) =>
    request<{ ok: boolean; version: string | null; error: string | null }>(
      "POST",
      `api/v1/arr/${app}/test`,
      body,
    ),
  apiKey: () => request<{ api_key: string; locked: boolean }>("GET", "api/v1/settings/api_key"),
  regenerateApiKey: () =>
    request<{ api_key: string; locked: boolean }>("POST", "api/v1/settings/api_key/regenerate"),
  testNotification: () => request<{ ok: boolean; error: string | null }>("POST", "api/v1/notifications/test"),
  backups: () => request<{ dir: string; keep: number; items: BackupItem[] }>("GET", "api/v1/system/backups"),
  backupNow: () => request<{ name: string; size: number }>("POST", "api/v1/system/backups"),
  logs: (limit = 200) => request<{ items: LogLine[] }>("GET", `api/v1/system/logs?limit=${limit}`),
  history: (filter: HistoryFilter, q: string) =>
    request<{ items: HistoryItem[]; counts: Record<HistoryFilter, number> }>(
      "GET",
      `api/v1/history/packages?filter=${filter}&q=${encodeURIComponent(q)}`,
    ),
  packageAction: (id: number, action: "start" | "pause" | "resume" | "retry") =>
    request<PackageView>("POST", `api/v1/packages/${id}/${action}`),
  deletePackage: (id: number, deleteFiles: boolean) =>
    request<void>("DELETE", `api/v1/packages/${id}?delete_files=${deleteFiles}`),
  fileAction: (id: number, action: "pause" | "resume" | "retry") =>
    request<PackageView>("POST", `api/v1/files/${id}/${action}`),
  reorder: (ids: number[]) => request<{ items: PackageView[] }>("POST", "api/v1/packages/reorder", { ids }),
  queue: (action: "pause" | "resume") => request<QueueState>("POST", `api/v1/queue/${action}`),
  resolve: (text: string) => request<ResolveResponse>("POST", "api/v1/linkgrabber/resolve", { text }),
  system: () => request<SystemInfo>("GET", "api/system"),
};
