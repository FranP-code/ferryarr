import { type FormEvent, type ReactNode, useCallback, useEffect, useId, useRef, useState } from "react";
import { Icon } from "../components/icons";
import { useToast } from "../components/Toasts";
import { Button, FieldRow, PageHeader, Panel, SkeletonRows, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { bytes, parseRate, speed, targetKind } from "../lib/format";
import type { BackupItem, ServerInfo, SettingsView, TargetOptions } from "../lib/types";

const APPS = [
  { app: "radarr", label: "Radarr", hint: "Movies", placeholder: "http://radarr:7878" },
  { app: "sonarr", label: "Sonarr", hint: "Series", placeholder: "http://sonarr:8989" },
  {
    app: "lidarr",
    label: "Lidarr",
    hint: "Music",
    placeholder: "http://lidarr:8686",
  },
] as const;
type App = (typeof APPS)[number]["app"];

const GIB = 1024 ** 3;

export function SettingsPage() {
  const toast = useToast();
  const [settings, setSettings] = useState<SettingsView | null>(null);
  const [server, setServer] = useState<ServerInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .settings()
      .then(setSettings)
      .catch((e: Error) => setError(e.message));
    api
      .server()
      .then(setServer)
      .catch(() => {});
  }, []);

  /** PATCH and adopt the result. Returns whether it worked. */
  const save = async (patch: Record<string, unknown>, ok = "Settings saved") => {
    try {
      setSettings(await api.patchSettings(patch));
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
        title="Settings"
        lede="Saved in ferryarr's database. A setting with an env lock comes from an environment variable and can only change there."
      />
      {error && <p className="text-flare text-sm">Couldn't load the settings: {error}</p>}
      {!settings && !error && <SkeletonRows rows={4} label="Loading settings" />}
      {settings && (
        <>
          <Connections settings={settings} save={save} />
          <Defaults settings={settings} save={save} />
          <Downloads settings={settings} save={save} server={server} />
          <Passwords settings={settings} save={save} />
          <Auth server={server} />
        </>
      )}
    </>
  );
}

type Save = (patch: Record<string, unknown>, ok?: string) => Promise<boolean>;

function Connections({ settings, save }: { settings: SettingsView; save: Save }) {
  return (
    <Panel
      id="connections"
      title="Connections"
      description="The *arr apps ferryarr imports into. Test checks the address and key without changing anything."
    >
      {APPS.map((a) => (
        <Connection key={a.app} {...a} settings={settings} save={save} />
      ))}
    </Panel>
  );
}

function Connection({
  app,
  label,
  hint,
  placeholder,
  settings,
  save,
}: {
  app: App;
  label: string;
  hint: string;
  placeholder: string;
  settings: SettingsView;
  save: Save;
}) {
  const uid = useId();
  const toast = useToast();
  const urlSetting = settings[`${app}_url`];
  const keySetting = settings[`${app}_api_key`];
  const [url, setUrl] = useState(urlSetting?.value ?? "");
  const [key, setKey] = useState("");
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const locked = Boolean(urlSetting?.locked || keySetting?.locked);
  const keySet = Boolean(keySetting?.value?.set);
  const dirty = url !== (urlSetting?.value ?? "") || key.trim() !== "";

  const runTest = async () => {
    setTesting(true);
    try {
      const r = await api.testArr(app, { url: url || undefined, api_key: key || undefined });
      setTest({ ok: r.ok, text: r.ok ? `Connected, version ${r.version}` : (r.error ?? "failed") });
    } catch (e) {
      setTest({ ok: false, text: (e as Error).message });
      toast((e as Error).message, "error");
    } finally {
      setTesting(false);
    }
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const patch: Record<string, unknown> = {};
    if (url !== (urlSetting?.value ?? "")) patch[`${app}_url`] = url.trim();
    if (key.trim()) patch[`${app}_api_key`] = key.trim();
    if (await save(patch, `${label} saved`)) setKey("");
  };

  return (
    <form
      onSubmit={onSubmit}
      className="grid gap-x-6 gap-y-2 border-rope border-b px-4 py-4 last:border-b-0 sm:grid-cols-[14rem_minmax(0,1fr)] sm:px-5"
      data-testid={`connection-${app}`}
    >
      <div>
        <h3 className="flex items-center gap-1.5 font-medium text-foam text-sm">
          {label}
          {locked && (
            <span
              className="inline-flex items-center gap-1 text-haze text-xs"
              title="Set by an environment variable"
            >
              <Icon name="lock" className="h-3 w-3" />
              env
            </span>
          )}
        </h3>
        <p className="text-mist text-xs">{hint}</p>
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <div className="flex flex-wrap gap-2">
          <div className="flex min-w-0 flex-1 basis-52 flex-col gap-1">
            <label htmlFor={`${uid}-url`} className="text-mist text-xs">
              URL
            </label>
            <input
              id={`${uid}-url`}
              type="url"
              className="field"
              value={url}
              placeholder={placeholder}
              disabled={urlSetting?.locked}
              onChange={(e) => setUrl(e.target.value)}
            />
          </div>
          <div className="flex min-w-0 flex-1 basis-52 flex-col gap-1">
            <label htmlFor={`${uid}-key`} className="text-mist text-xs">
              API key
            </label>
            <input
              id={`${uid}-key`}
              type="password"
              autoComplete="off"
              className="field"
              value={key}
              placeholder={keySet ? "saved, type to replace" : "from the app's Settings › General"}
              disabled={keySetting?.locked}
              onChange={(e) => setKey(e.target.value)}
            />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={runTest} disabled={testing} data-testid={`test-${app}`}>
            {testing ? "Testing…" : "Test"}
          </Button>
          <Button type="submit" variant="primary" disabled={!dirty || locked}>
            Save
          </Button>
          {test && (
            <span
              role="status"
              className={`flex items-center gap-1.5 text-sm ${test.ok ? "text-tide" : "text-flare"}`}
              data-testid={`test-result-${app}`}
              data-ok={test.ok}
            >
              <Icon name={test.ok ? "check" : "warn"} className="h-3.5 w-3.5" />
              {test.text}
            </span>
          )}
        </div>
      </div>
    </form>
  );
}

function Defaults({ settings, save }: { settings: SettingsView; save: Save }) {
  const uid = useId();
  const [language, setLanguage] = useState(settings.default_language.value);
  const [opts, setOpts] = useState<Partial<Record<"radarr" | "sonarr" | "lidarr", TargetOptions | null>>>({});
  const roots = settings.default_root_folders?.value ?? {};
  const profiles = settings.default_quality_profiles?.value ?? {};

  useEffect(() => {
    for (const app of ["radarr", "sonarr", "lidarr"] as const) {
      api
        .targetOptions(app)
        .then((o) => setOpts((x) => ({ ...x, [app]: o })))
        .catch(() => setOpts((x) => ({ ...x, [app]: null })));
    }
  }, []);

  const langs = [
    ...new Set([...(opts.radarr?.languages ?? []), ...(opts.sonarr?.languages ?? [])].map((l) => l.name)),
  ];

  return (
    <Panel
      id="defaults"
      title="Defaults"
      description="Used for new packages and for items added from the target picker."
    >
      <FieldRow
        label="Language"
        htmlFor={`${uid}-lang`}
        locked={settings.default_language.locked}
        hint="Recorded on every imported file unless a package says otherwise."
      >
        <form
          className="flex min-w-0 flex-1 flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            save({ default_language: language.trim() }, "Default language saved");
          }}
        >
          <input
            id={`${uid}-lang`}
            list={`${uid}-langs`}
            className="field min-w-0 flex-1 basis-48"
            value={language}
            disabled={settings.default_language.locked}
            onChange={(e) => setLanguage(e.target.value)}
          />
          <datalist id={`${uid}-langs`}>
            {langs.map((l) => (
              <option key={l} value={l} />
            ))}
          </datalist>
          <Button
            type="submit"
            disabled={language === settings.default_language.value || settings.default_language.locked}
          >
            Save
          </Button>
        </form>
      </FieldRow>
      <FieldRow
        label="Import automatically"
        locked={settings.auto_import.locked}
        hint="Off: every package with a target stops in Needs review."
      >
        <Toggle
          checked={settings.auto_import.value}
          disabled={settings.auto_import.locked}
          onChange={(v) => save({ auto_import: v }, v ? "Auto-import on" : "Auto-import off")}
          label="Import automatically"
        />
      </FieldRow>
      <FieldRow
        label="Clean up after import"
        locked={settings.cleanup_after_import.locked}
        hint="Delete what's left in the package folder once everything is imported."
      >
        <Toggle
          checked={settings.cleanup_after_import.value}
          disabled={settings.cleanup_after_import.locked}
          onChange={(v) => save({ cleanup_after_import: v })}
          label="Clean up after import"
        />
      </FieldRow>
      {(["radarr", "sonarr", "lidarr"] as const).map((app) => {
        const o = opts[app];
        const name = targetKind(app).label;
        return (
          <FieldRow
            key={app}
            label={`${name} root folder and profile`}
            htmlFor={`${uid}-${app}-root`}
            locked={settings.default_root_folders?.locked}
            hint={o === null ? `${name} isn't reachable: connect it above first.` : undefined}
          >
            <label className="sr-only" htmlFor={`${uid}-${app}-root`}>
              {name} root folder
            </label>
            <select
              id={`${uid}-${app}-root`}
              className="field min-w-0 flex-1 basis-44"
              value={roots[app] ?? ""}
              disabled={!o || settings.default_root_folders?.locked}
              onChange={(e) =>
                save(
                  { default_root_folders: { ...roots, [app]: e.target.value } },
                  `${name} root folder saved`,
                )
              }
            >
              <option value="">Ask (or the only one)</option>
              {o?.root_folders.map((r) => (
                <option key={r.id} value={r.path}>
                  {r.path}
                </option>
              ))}
            </select>
            <label className="sr-only" htmlFor={`${uid}-${app}-profile`}>
              {name} quality profile
            </label>
            <select
              id={`${uid}-${app}-profile`}
              className="field min-w-0 flex-1 basis-36"
              value={profiles[app] ?? ""}
              disabled={!o || settings.default_quality_profiles?.locked}
              onChange={(e) =>
                save(
                  { default_quality_profiles: { ...profiles, [app]: e.target.value } },
                  `${name} profile saved`,
                )
              }
            >
              <option value="">First profile</option>
              {o?.quality_profiles.map((p) => (
                <option key={p.id} value={p.name}>
                  {p.name}
                </option>
              ))}
            </select>
          </FieldRow>
        );
      })}
    </Panel>
  );
}

function NumberSetting({
  label,
  hint,
  locked,
  value,
  min,
  max,
  onSave,
  suffix,
}: {
  label: string;
  hint?: ReactNode;
  locked: boolean;
  value: number;
  min: number;
  max?: number;
  onSave: (n: number) => void;
  suffix?: string;
}) {
  const uid = useId();
  const [v, setV] = useState(String(value));
  useEffect(() => setV(String(value)), [value]);
  const n = Number(v);
  const valid = v.trim() !== "" && Number.isFinite(n) && n >= min && (max === undefined || n <= max);
  return (
    <FieldRow label={label} hint={hint} locked={locked} htmlFor={uid}>
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) onSave(n);
        }}
      >
        <input
          id={uid}
          type="number"
          min={min}
          max={max}
          step="any"
          className="field w-28"
          value={v}
          disabled={locked}
          aria-invalid={!valid}
          onChange={(e) => setV(e.target.value)}
        />
        {suffix && <span className="text-mist text-sm">{suffix}</span>}
        <Button type="submit" disabled={!valid || n === value || locked}>
          Save
        </Button>
      </form>
    </FieldRow>
  );
}

function Downloads({
  settings,
  save,
  server,
}: {
  settings: SettingsView;
  save: Save;
  server: ServerInfo | null;
}) {
  const uid = useId();
  const limit = settings.speed_limit.value;
  const [rate, setRate] = useState(limit ? speed(limit).replace("/s", "") : "");
  const parsed = parseRate(rate);
  return (
    <Panel id="downloads" title="Downloads">
      <NumberSetting
        label="Downloads at once"
        hint="Across every host. Each host also has its own limit (Hosts)."
        locked={settings.max_concurrent.locked}
        value={settings.max_concurrent.value}
        min={1}
        max={50}
        onSave={(n) => save({ max_concurrent: n })}
      />
      <NumberSetting
        label="Per host by default"
        locked={settings.max_per_host.locked}
        value={settings.max_per_host.value}
        min={1}
        max={50}
        onSave={(n) => save({ max_per_host: n })}
      />
      <FieldRow
        label="Speed limit"
        htmlFor={`${uid}-rate`}
        locked={settings.speed_limit.locked}
        hint="For all downloads together, e.g. 2.5 MB. Empty or 0 means no limit."
      >
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (parsed !== null)
              save({ speed_limit: parsed }, parsed ? `Limited to ${speed(parsed)}` : "Speed limit off");
          }}
        >
          <input
            id={`${uid}-rate`}
            className="field w-32"
            value={rate}
            placeholder="no limit"
            disabled={settings.speed_limit.locked}
            aria-invalid={parsed === null}
            onChange={(e) => setRate(e.target.value)}
          />
          <span className="text-mist text-sm">per second</span>
          <Button type="submit" disabled={parsed === null || parsed === limit || settings.speed_limit.locked}>
            Save
          </Button>
          <span className="text-mist text-xs">Now: {limit ? speed(limit) : "no limit"}</span>
        </form>
      </FieldRow>
      <NumberSetting
        label="Free space to keep"
        hint="A package doesn't start, and the queue pauses, when free space would drop below this."
        locked={settings.disk_margin_bytes.locked}
        value={Math.round((settings.disk_margin_bytes.value / GIB) * 10) / 10}
        min={0}
        suffix="GiB"
        onSave={(n) => save({ disk_margin_bytes: Math.round(n * GIB) })}
      />
      <NumberSetting
        label="Attempts per file"
        hint="Network errors retry with a growing wait. Quota waits don't count."
        locked={settings.max_attempts.locked}
        value={settings.max_attempts.value}
        min={1}
        max={100}
        onSave={(n) => save({ max_attempts: n })}
      />
      <FieldRow label="Delete archives after extracting" locked={settings.delete_archives.locked}>
        <Toggle
          checked={settings.delete_archives.value}
          disabled={settings.delete_archives.locked}
          onChange={(v) => save({ delete_archives: v })}
          label="Delete archives after extracting"
        />
      </FieldRow>
      <FieldRow
        label="Download folder"
        hint="Set with FERRYARR_DOWNLOAD_DIR. Radarr and Sonarr must see it at the same path."
        locked
      >
        <code className="break-all rounded bg-water px-2 py-1 text-foam text-sm" data-testid="download-dir">
          {server?.download_dir ?? "…"}
        </code>
      </FieldRow>
    </Panel>
  );
}

function Passwords({ settings, save }: { settings: SettingsView; save: Save }) {
  const uid = useId();
  const [items, setItems] = useState<string[] | null>(null);
  const [draft, setDraft] = useState("");
  const [shown, setShown] = useState(false);
  const locked = settings.archive_passwords.locked;
  const count = settings.archive_passwords.value.count;

  // biome-ignore lint/correctness/useExhaustiveDependencies: reload when the saved count changes
  useEffect(() => {
    api
      .passwords()
      .then((r) => setItems(r.items))
      .catch(() => setItems(null));
  }, [count]);

  const update = (next: string[], ok: string) => save({ archive_passwords: next }, ok);

  return (
    <Panel
      id="passwords"
      title="Archive passwords"
      description="Tried in order on every archive, after the package's own passwords."
      actions={
        items && items.length > 0 ? (
          <Button variant="ghost" onClick={() => setShown(!shown)} aria-pressed={shown}>
            {shown ? "Hide" : "Show"}
          </Button>
        ) : undefined
      }
    >
      {locked && (
        <p className="flex items-center gap-1.5 border-rope border-b px-5 py-2.5 text-haze text-sm">
          <Icon name="lock" className="h-3.5 w-3.5" /> Set by FERRYARR_ARCHIVE_PASSWORDS.
        </p>
      )}
      <ul aria-label="Saved passwords" data-testid="password-list">
        {items?.length === 0 && <li className="px-5 py-3 text-mist text-sm">No passwords yet.</li>}
        {items?.map((p, i) => (
          <li key={p} className="flex items-center gap-3 border-rope border-b px-5 py-2 text-sm">
            <code className="min-w-0 flex-1 break-all text-foam">
              {shown ? p : "•".repeat(Math.min(16, p.length))}
            </code>
            {!locked && (
              <Button
                variant="ghost"
                className="px-2 py-0.5"
                aria-label={`Remove password ${i + 1}`}
                onClick={() =>
                  update(
                    items.filter((_, j) => j !== i),
                    "Password removed",
                  )
                }
              >
                <Icon name="trash" className="h-3.5 w-3.5" />
              </Button>
            )}
          </li>
        ))}
      </ul>
      {!locked && (
        <form
          className="flex flex-wrap gap-2 px-5 py-3"
          onSubmit={async (e) => {
            e.preventDefault();
            const v = draft.trim();
            if (!v || !items) return;
            if (items.includes(v)) {
              setDraft("");
              return;
            }
            if (await update([...items, v], "Password added")) setDraft("");
          }}
        >
          <label htmlFor={`${uid}-new`} className="sr-only">
            New archive password
          </label>
          <input
            id={`${uid}-new`}
            className="field min-w-0 flex-1 basis-56"
            value={draft}
            autoComplete="off"
            placeholder="Add a password"
            onChange={(e) => setDraft(e.target.value)}
          />
          <Button type="submit" disabled={!draft.trim() || !items}>
            Add
          </Button>
        </form>
      )}
    </Panel>
  );
}

const AUTH_TEXT: Record<string, string> = {
  none: "None: anyone who can reach ferryarr can use it. Put it behind a reverse proxy with its own login.",
  basic: "Basic: the browser asks for a user name and password.",
  form: "Form: a login page and a session cookie.",
};

const LINK_BUTTON =
  "inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-sm transition-colors";

/** The bookmarklet: opens this ferryarr's Add page with the current tab's URL. */
export function bookmarkletCode(addUrl: string, apiKey?: string): string {
  const key = apiKey ? `&apikey=${encodeURIComponent(apiKey)}` : "";
  return `javascript:(()=>{window.open(${JSON.stringify(addUrl)}+"?links="+encodeURIComponent(location.href)+${JSON.stringify(key)},"_blank")})();`;
}

function Auth({ server }: { server: ServerInfo | null }) {
  const toast = useToast();
  const [key, setKey] = useState<string | null>(null);
  const [shown, setShown] = useState(false);
  const [withKey, setWithKey] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const locked = server?.api_key_locked ?? false;

  useEffect(() => {
    api
      .apiKey()
      .then((r) => setKey(r.api_key))
      .catch(() => setKey(null));
  }, []);

  const addUrl = new URL("add", document.baseURI).toString();
  const code = bookmarkletCode(addUrl, withKey && key ? key : undefined);

  const copy = async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast(`${what} copied`);
    } catch {
      toast(`Couldn't copy the ${what.toLowerCase()}: select it and copy by hand`, "error");
    }
  };

  const regenerate = async () => {
    try {
      const r = await api.regenerateApiKey();
      setKey(r.api_key);
      setShown(true);
      toast("New API key: update your tools and shortcuts");
    } catch (e) {
      toast((e as Error).message, "error");
    }
    setConfirming(false);
  };

  return (
    <>
      <Panel
        id="auth"
        title="Security"
        description="The login mode comes from FERRYARR_AUTH. The API key works in every mode, as the X-Api-Key header or ?apikey=."
        actions={
          server && server.auth !== "none" ? (
            <a
              className={`${LINK_BUTTON} text-mist hover:bg-hull-2 hover:text-foam`}
              href={new URL("logout", document.baseURI).toString()}
            >
              Sign out
            </a>
          ) : undefined
        }
      >
        <FieldRow label="Authentication" locked>
          <span className="text-foam text-sm" data-testid="auth-mode">
            {server ? (AUTH_TEXT[server.auth] ?? server.auth) : "…"}
            {server?.auth_username ? ` Signed in as ${server.auth_username}.` : ""}
          </span>
        </FieldRow>
        <FieldRow
          label="API key"
          hint={locked ? "Set by FERRYARR_API_KEY." : "Regenerating it stops the old key at once."}
          locked={locked}
        >
          <code className="min-w-0 break-all text-foam text-sm" data-testid="api-key">
            {key === null ? "…" : shown ? key : "•".repeat(32)}
          </code>
          <Button variant="ghost" onClick={() => setShown(!shown)} aria-pressed={shown} disabled={!key}>
            {shown ? "Hide" : "Show"}
          </Button>
          <Button variant="ghost" onClick={() => key && copy(key, "API key")} disabled={!key}>
            Copy
          </Button>
          {!locked &&
            (confirming ? (
              <>
                <Button variant="danger" onClick={regenerate}>
                  Yes, regenerate
                </Button>
                <Button variant="ghost" onClick={() => setConfirming(false)}>
                  Cancel
                </Button>
              </>
            ) : (
              <Button variant="ghost" onClick={() => setConfirming(true)} disabled={!key}>
                Regenerate
              </Button>
            ))}
        </FieldRow>
        <FieldRow label="Base path" locked>
          <span className="text-foam text-sm">{server ? server.url_base || "/" : "…"}</span>
        </FieldRow>
      </Panel>
      <Panel
        id="bookmarklet"
        title="Send links to ferryarr"
        description="Drag the button to your bookmarks bar. On a file host's page, click it: ferryarr's Add page opens with that link, checked and ready."
      >
        <FieldRow
          label="Bookmarklet"
          hint="Drag it to the bookmarks bar, or copy the code into a new bookmark."
        >
          <BookmarkletLink code={code} />
          <Button variant="ghost" onClick={() => copy(code, "Bookmarklet")}>
            Copy code
          </Button>
        </FieldRow>
        <FieldRow
          label="Include the API key"
          hint="Only for browsers that aren't signed in to ferryarr. Anyone with the bookmark has the key."
        >
          <Toggle checked={withKey} onChange={setWithKey} label="Include the API key" disabled={!key} />
        </FieldRow>
        <FieldRow label="Add link" hint="For phone share shortcuts: append the URL-encoded link.">
          <code className="min-w-0 break-all text-foam text-sm" data-testid="add-url">
            {addUrl}?links=
          </code>
        </FieldRow>
      </Panel>
      <Notifications server={server} />
      <Backups server={server} />
    </>
  );
}

/** React 19 refuses javascript: hrefs, so the bookmarklet's href is set on the DOM node. */
function BookmarkletLink({ code }: { code: string }) {
  const ref = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    ref.current?.setAttribute("href", code);
  }, [code]);
  return (
    // The real href (javascript:…) is set by the effect above; this one is replaced before anyone sees it.
    <a
      ref={ref}
      href="#bookmarklet"
      className={`${LINK_BUTTON} cursor-grab bg-buoy font-semibold text-buoy-ink hover:bg-buoy-hi`}
      data-testid="bookmarklet"
      title="Drag me to the bookmarks bar"
    >
      Send to ferryarr
    </a>
  );
}

function Notifications({ server }: { server: ServerInfo | null }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const n = server?.notifications;
  return (
    <Panel
      id="notifications"
      title="Notifications"
      description="Through an Apprise API server (FERRYARR_APPRISE_URL). Each package notifies once per state."
    >
      <FieldRow label="Apprise" locked>
        <span className="text-foam text-sm" data-testid="notify-status">
          {!server ? "…" : n?.configured ? `On: ${n.on.map((x) => x.replace("_", " ")).join(", ")}` : "Off"}
        </span>
        {n?.configured && (
          <Button
            variant="ghost"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                const r = await api.testNotification();
                toast(r.ok ? "Test notification sent" : `Not sent: ${r.error}`, r.ok ? "ok" : "error");
              } catch (e) {
                toast((e as Error).message, "error");
              }
              setBusy(false);
            }}
          >
            Send a test
          </Button>
        )}
      </FieldRow>
    </Panel>
  );
}

function Backups({ server }: { server: ServerInfo | null }) {
  const toast = useToast();
  const [items, setItems] = useState<BackupItem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    api
      .backups()
      .then((r) => setItems(r.items))
      .catch(() => setItems(null));
  }, []);
  useEffect(load, [load]);
  return (
    <Panel
      id="backups"
      title="Backups"
      description={`A daily copy of the database${server?.backups ? `, the newest ${server.backups.keep} kept in ${server.backups.dir}` : ""}. Restore with ferryarr restore <file> while the server is stopped.`}
      actions={
        <Button
          variant="ghost"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            try {
              const r = await api.backupNow();
              toast(`Backed up to ${r.name}`);
              load();
            } catch (e) {
              toast((e as Error).message, "error");
            }
            setBusy(false);
          }}
        >
          Back up now
        </Button>
      }
    >
      <ul aria-label="Backups" data-testid="backup-list">
        {items === null && <li className="px-5 py-3 text-mist text-sm">…</li>}
        {items?.length === 0 && <li className="px-5 py-3 text-mist text-sm">No backup yet.</li>}
        {items?.map((b) => (
          <li
            key={b.name}
            className="flex items-center gap-3 border-rope border-b px-5 py-2 text-sm last:border-b-0"
          >
            <code className="min-w-0 flex-1 break-all text-foam">{b.name}</code>
            <span className="text-mist">{bytes(b.size)}</span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}
