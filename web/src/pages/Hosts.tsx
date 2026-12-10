import { useEffect, useId, useState } from "react";
import { hostMark } from "../components/HostBadge";
import { Icon } from "../components/icons";
import { useToast } from "../components/Toasts";
import { Button, PageHeader, SkeletonRows, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { when } from "../lib/format";
import type { HostView } from "../lib/types";

const CAPS: { key: keyof HostView["capabilities"]; label: string }[] = [
  { key: "folders", label: "Folders" },
  { key: "resume", label: "Resume" },
  { key: "account", label: "Optional account" },
  { key: "needs_account", label: "Needs an account" },
  { key: "captcha", label: "Captcha" },
];

/** Success rate as a whole percentage, or null without any attempt yet. */
export function health(stats: HostView["stats"]): number | null {
  const n = stats.success + stats.failure;
  return n === 0 ? null : Math.round((stats.success / n) * 100);
}

/** "api_key" -> "API key", "email" -> "Email". */
export function fieldLabel(f: string): string {
  const s = f.replace(/_/g, " ").replace(/\bapi\b/i, "API");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function HostsPage() {
  const toast = useToast();
  const [hosts, setHosts] = useState<HostView[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .hosts()
      .then((r) => setHosts(r.items))
      .catch((e: Error) => setError(e.message));
  }, []);

  const patch = async (name: string, body: Parameters<typeof api.patchHost>[1], ok: string) => {
    try {
      const h = await api.patchHost(name, body);
      setHosts((hs) => hs?.map((x) => (x.name === name ? h : x)) ?? null);
      toast(ok);
      return true;
    } catch (e) {
      toast((e as Error).message, "error");
      return false;
    }
  };

  return (
    <>
      <PageHeader
        title="Hosts"
        lede="What each file host supports, how it's been doing, and how many downloads it runs at once."
      />
      {error && <p className="text-flare text-sm">Couldn't load the hosts: {error}</p>}
      {!hosts && !error && <SkeletonRows rows={4} label="Loading hosts" />}
      {hosts && (
        <ul className="grid gap-3 lg:grid-cols-2" aria-label="Hosts">
          {hosts.map((h) => (
            <HostCard key={h.name} host={h} onPatch={patch} />
          ))}
        </ul>
      )}
    </>
  );
}

function HostCard({
  host,
  onPatch,
}: {
  host: HostView;
  onPatch: (name: string, body: Parameters<typeof api.patchHost>[1], ok: string) => Promise<boolean>;
}) {
  const uid = useId();
  const { mark, color } = hostMark(host.name);
  const pct = health(host.stats);
  const [conc, setConc] = useState(host.concurrency === null ? "" : String(host.concurrency));
  const [creds, setCreds] = useState<Record<string, string>>({});
  const label = host.label || host.name;
  const dirtyCreds = Object.values(creds).some((v) => v.trim());

  return (
    <li
      className={`flex flex-col rounded-lg border border-rope bg-hull ${host.enabled ? "" : "opacity-70"}`}
      data-testid="host-card"
      data-host={host.name}
    >
      <div className="flex items-start gap-3 px-4 pt-4 pb-3">
        <span
          aria-hidden="true"
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md font-bold text-sm text-white"
          style={{ backgroundColor: color }}
        >
          {mark}
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="condensed font-semibold text-foam text-lg leading-tight">{label}</h2>
          <p className="break-words text-mist text-xs">
            {host.domains.length === 0 || host.domains.includes("*")
              ? host.name === "ytdlp"
                ? "Any site yt-dlp supports"
                : "Any other http(s) link"
              : host.domains.join(", ")}
          </p>
        </div>
        <span className="flex items-center gap-2 text-mist text-xs">
          {host.enabled ? "On" : "Off"}
          <Toggle
            checked={host.enabled}
            onChange={(v) => onPatch(host.name, { enabled: v }, `${label} ${v ? "enabled" : "disabled"}`)}
            label={`Enable ${label}`}
          />
        </span>
      </div>
      <ul className="flex flex-wrap gap-1.5 px-4 pb-3" aria-label={`${label} capabilities`}>
        {CAPS.filter((c) => host.capabilities[c.key]).map((c) => (
          <li
            key={c.key}
            className={`rounded-full border px-2 py-px text-xs ${
              c.key === "captcha" || c.key === "needs_account"
                ? "border-flare/45 text-flare"
                : "border-rope text-mist"
            }`}
          >
            {c.label}
          </li>
        ))}
      </ul>
      <div className="grid grid-cols-3 border-rope border-y text-center" data-testid="host-health">
        <div className="px-2 py-2.5">
          <div className="condensed font-semibold text-foam text-lg">{host.stats.success}</div>
          <div className="text-mist text-xs">succeeded</div>
        </div>
        <div className="border-rope border-x px-2 py-2.5">
          <div
            className={`condensed font-semibold text-lg ${host.stats.failure ? "text-flare" : "text-foam"}`}
          >
            {host.stats.failure}
          </div>
          <div className="text-mist text-xs">failed</div>
        </div>
        <div className="px-2 py-2.5">
          <div
            className={`condensed font-semibold text-lg ${pct === null ? "text-mist" : pct >= 80 ? "text-tide" : pct >= 50 ? "text-buoy" : "text-flare"}`}
          >
            {pct === null ? "–" : `${pct}%`}
          </div>
          <div className="text-mist text-xs">health</div>
        </div>
      </div>
      {host.stats.last_error && (
        <p className="border-rope border-b px-4 py-2 text-flare text-xs">
          Last error{host.stats.last_at ? ` (${when(host.stats.last_at)})` : ""}: {host.stats.last_error}
        </p>
      )}
      <form
        className="flex flex-wrap items-end gap-2 px-4 py-3"
        onSubmit={(e) => {
          e.preventDefault();
          const v = conc.trim();
          const n = v === "" ? null : Number(v);
          onPatch(host.name, { concurrency: n }, `${label}: ${n ?? "default"} at once`);
        }}
      >
        <div className="flex flex-col gap-1">
          <label htmlFor={`${uid}-conc`} className="text-mist text-xs">
            Downloads at once
          </label>
          <input
            id={`${uid}-conc`}
            type="number"
            min={1}
            max={50}
            value={conc}
            placeholder={`${host.effective_concurrency} (default)`}
            onChange={(e) => setConc(e.target.value)}
            className="field w-36"
          />
        </div>
        <Button type="submit" disabled={conc === (host.concurrency === null ? "" : String(host.concurrency))}>
          Save
        </Button>
        <span className="pb-1.5 text-mist text-xs">Now {host.effective_concurrency}</span>
      </form>
      {host.credential_fields.length > 0 && (
        <form
          className="flex flex-col gap-2 border-rope border-t px-4 py-3"
          data-testid="host-credentials"
          onSubmit={async (e) => {
            e.preventDefault();
            const body: Record<string, string> = {};
            for (const [k, v] of Object.entries(creds)) if (v.trim()) body[k] = v;
            if (await onPatch(host.name, { credentials: body }, `${label} account saved`)) setCreds({});
          }}
        >
          <div className="flex items-center gap-2 text-sm">
            <Icon name="lock" className="h-3.5 w-3.5 text-mist" />
            <span className="font-medium text-foam">Account</span>
            <span className="text-mist text-xs" data-testid="host-credentials-state">
              {host.has_credentials
                ? `Saved: ${host.credential_fields_set.join(", ")}`
                : "Not set (public links work without it)"}
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {host.credential_fields.map((f) => (
              <div key={f} className="flex min-w-0 flex-1 basis-40 flex-col gap-1">
                <label htmlFor={`${uid}-${f}`} className="text-mist text-xs">
                  {fieldLabel(f)}
                </label>
                <input
                  id={`${uid}-${f}`}
                  type={/pass|secret|token|key/i.test(f) ? "password" : "text"}
                  autoComplete="off"
                  value={creds[f] ?? ""}
                  placeholder={host.credential_fields_set.includes(f) ? "saved, type to replace" : ""}
                  onChange={(e) => setCreds((c) => ({ ...c, [f]: e.target.value }))}
                  className="field"
                />
              </div>
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="primary" disabled={!dirtyCreds}>
              Save account
            </Button>
            {host.has_credentials && (
              <Button
                variant="danger"
                onClick={() => onPatch(host.name, { credentials: null }, `${label} account removed`)}
              >
                Remove account
              </Button>
            )}
          </div>
          <p className="text-mist text-xs">Write-only: saved values are never shown again.</p>
        </form>
      )}
    </li>
  );
}
