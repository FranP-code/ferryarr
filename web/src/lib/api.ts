import type { HostView, PackageView, QueueState, ResolveResponse, SystemInfo } from "./types";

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

export const api = {
  packages: () => request<{ items: PackageView[]; queue: QueueState }>("GET", "api/v1/packages"),
  createPackage: (body: {
    name?: string;
    links: string[];
    excluded?: Record<string, string[]>;
    start?: boolean;
    options?: { passwords?: string[]; delete_archives?: boolean };
  }) => request<PackageView>("POST", "api/v1/packages", body),
  extract: (id: number, passwords?: string[]) =>
    request<PackageView>(
      "POST",
      `api/v1/packages/${id}/extract`,
      passwords?.length ? { passwords } : undefined,
    ),
  hosts: () => request<{ items: HostView[] }>("GET", "api/v1/hosts"),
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
