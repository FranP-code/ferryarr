const UNITS = ["B", "KB", "MB", "GB", "TB"];

export function bytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "?";
  let v = n;
  let i = 0;
  while (v >= 1000 && i < UNITS.length - 1) {
    v /= 1000;
    i++;
  }
  const digits = i === 0 || v >= 100 ? 0 : v >= 10 ? 1 : 2;
  return `${v.toFixed(digits)} ${UNITS[i]}`;
}

export function speed(n: number): string {
  return n > 0 ? `${bytes(n)}/s` : "";
}

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(sec).padStart(2, "0")}s`;
  return `${sec}s`;
}

export function percent(done: number, size: number | null): number {
  if (!size || size <= 0) return 0;
  return Math.min(100, Math.max(0, (done / size) * 100));
}

/** A short local date and time, e.g. "12 Dec, 14:05" (with the year when it isn't this year). */
export function when(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const sameYear = d.getFullYear() === now.getFullYear();
  const date = d.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    ...(sameYear ? {} : { year: "numeric" }),
  });
  const time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${date}, ${time}`;
}

/** Parse "2.5 MB/s"-style input as bytes per second (decimal units, like `bytes`). 0 or "" = off. */
export function parseRate(text: string): number | null {
  const m = text.trim().match(/^(\d+(?:\.\d+)?)\s*(b|kb|mb|gb)?(?:\/s)?$/i);
  if (!text.trim()) return 0;
  if (!m) return null;
  const mult: Record<string, number> = { b: 1, kb: 1e3, mb: 1e6, gb: 1e9 };
  return Math.round(Number(m[1]) * (mult[(m[2] ?? "mb").toLowerCase()] ?? 1e6));
}

/** Icon, kind and app name for a target app. */
export function targetKind(app: string): { icon: "film" | "tv" | "music"; kind: string; label: string } {
  if (app === "radarr") return { icon: "film", kind: "Movie", label: "Radarr" };
  if (app === "lidarr") return { icon: "music", kind: "Album", label: "Lidarr" };
  return { icon: "tv", kind: "Series", label: "Sonarr" };
}
