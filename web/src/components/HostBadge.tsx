/** A tiny host mark: a colored rounded square with a short monogram. No external assets. */
const HOSTS: Record<string, { mark: string; color: string }> = {
  mediafire: { mark: "MF", color: "#1f7ae0" },
  gdrive: { mark: "GD", color: "#1e8e3e" },
  mega: { mark: "M", color: "#d9272e" },
  pixeldrain: { mark: "PD", color: "#2a9d8f" },
  dropbox: { mark: "DB", color: "#0061fe" },
  onedrive: { mark: "OD", color: "#0364b8" },
  gofile: { mark: "GF", color: "#7b61ff" },
  "1fichier": { mark: "1F", color: "#e07b1f" },
  ytdlp: { mark: "YT", color: "#c4302b" },
  http: { mark: "↓", color: "#5b6b7f" },
};

export function hostMark(plugin: string | null | undefined): { mark: string; color: string } {
  if (plugin && HOSTS[plugin]) return HOSTS[plugin];
  return { mark: (plugin ?? "?").slice(0, 2).toUpperCase(), color: "#5b6b7f" };
}

export function HostBadge({ plugin, label }: { plugin: string | null | undefined; label?: string | null }) {
  const { mark, color } = hostMark(plugin);
  return (
    <span className="inline-flex items-center gap-2" data-testid="host-badge" data-plugin={plugin ?? ""}>
      <span
        aria-hidden="true"
        className="inline-flex h-5 min-w-5 items-center justify-center rounded px-1 font-bold text-[10px] text-white leading-none"
        style={{ backgroundColor: color }}
      >
        {mark}
      </span>
      <span className="font-semibold text-foam">{label ?? plugin ?? "unknown host"}</span>
    </span>
  );
}
