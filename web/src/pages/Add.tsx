import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { HostBadge } from "../components/HostBadge";
import { Icon } from "../components/icons";
import { type PickedTarget, TargetPicker } from "../components/TargetPicker";
import { useToast } from "../components/Toasts";
import { Button, PageHeader, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { bytes } from "../lib/format";
import type { ErrorKind, ResolvedFile, ResolveResponse } from "../lib/types";

const fileId = (url: string, key: string) => `${url}\n${key}`;

const ERROR_LABELS: Record<ErrorKind, string> = {
  offline: "Offline",
  quota: "Quota exceeded, try later",
  unavailable: "Host temporarily unavailable, try later",
  captcha: "Needs a captcha (unsupported)",
  auth: "Needs an account",
  unsupported: "Unsupported",
  blocked: "Blocked: private address",
  error: "Could not check this link",
};

export function errorLabel(kind: ErrorKind | null | undefined): string {
  return ERROR_LABELS[kind ?? "error"] ?? ERROR_LABELS.error;
}

function summary(c: NonNullable<ResolveResponse["counts"]>): string {
  const parts = [`${c.online} ${c.online === 1 ? "file" : "files"} online`];
  if (c.offline) parts.push(`${c.offline} offline`);
  if (c.failed_links) parts.push(`${c.failed_links} ${c.failed_links === 1 ? "link" : "links"} failed`);
  return parts.join(", ");
}

/** Files grouped by folder (rel_path), root files first, folders sorted by path. */
export function folderTree(
  files: ResolvedFile[],
): { folder: string; depth: number; files: ResolvedFile[] }[] {
  const groups = new Map<string, ResolvedFile[]>();
  for (const f of files) {
    const k = f.rel_path ?? "";
    groups.set(k, [...(groups.get(k) ?? []), f]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (a === "" ? -1 : b === "" ? 1 : a.localeCompare(b)))
    .map(([folder, fs]) => ({ folder, depth: folder ? folder.split("/").length : 0, files: fs }));
}

interface Defaults {
  language: string;
  auto_import: boolean;
  delete_archives: boolean;
}

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
const SHORTCUT = isMac ? "⌘ Enter" : "Ctrl Enter";

export function AddPage({ onStarted }: { onStarted: () => void }) {
  const toast = useToast();
  const [text, setText] = useState(() => new URLSearchParams(window.location.search).get("links") ?? "");
  const [name, setName] = useState("");
  const [passwords, setPasswords] = useState("");
  const [target, setTarget] = useState<PickedTarget | null>(null);
  const [result, setResult] = useState<ResolveResponse | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"resolve" | "start" | null>(null);
  const [defaults, setDefaults] = useState<Defaults>({
    language: "Spanish (Latino)",
    auto_import: true,
    delete_archives: true,
  });
  const [language, setLanguage] = useState<string | null>(null);
  const [languages, setLanguages] = useState<string[]>([]);
  const [autoImport, setAutoImport] = useState<boolean | null>(null);
  const [deleteArchives, setDeleteArchives] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .settings()
      .then((s) =>
        setDefaults((d) => ({
          language: typeof s.default_language?.value === "string" ? s.default_language.value : d.language,
          auto_import: typeof s.auto_import?.value === "boolean" ? s.auto_import.value : d.auto_import,
          delete_archives:
            typeof s.delete_archives?.value === "boolean" ? s.delete_archives.value : d.delete_archives,
        })),
      )
      .catch(() => {});
  }, []);

  // The language list comes from the target's app (names as the *arr knows them).
  useEffect(() => {
    if (!target) return;
    api
      .targetOptions(target.app)
      .then((o) => setLanguages(Array.isArray(o.languages) ? o.languages.map((l) => l.name) : []))
      .catch(() => {});
  }, [target]);

  const resolve = useCallback(async () => {
    if (!text.trim()) return;
    setBusy("resolve");
    try {
      const r = await api.resolve(text);
      setResult(r);
      const all = new Set<string>();
      for (const l of r.links) for (const f of l.files) if (f.online) all.add(fileId(l.url, f.key));
      setChecked(all);
      const first = r.links.find((l) => l.files.length > 0)?.files[0];
      if (first) setName((n) => n || first.name.replace(/\.[^.]{1,5}$/, ""));
      if (r.urls.length === 0) toast("No http(s) links found in that text", "error");
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(null);
    }
  }, [text, toast]);

  // Prefilled from /add?links=…: check them straight away.
  // biome-ignore lint/correctness/useExhaustiveDependencies: run once on mount
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("links")) resolve();
  }, []);

  const selectedSize = useMemo(() => {
    if (!result) return 0;
    let n = 0;
    for (const l of result.links)
      for (const f of l.files) if (checked.has(fileId(l.url, f.key))) n += f.size ?? 0;
    return n;
  }, [result, checked]);

  const count = checked.size;

  const start = useCallback(async () => {
    if (!result) return;
    const links: string[] = [];
    const excluded: Record<string, string[]> = {};
    for (const l of result.links) {
      const keep = l.files.filter((f) => checked.has(fileId(l.url, f.key)));
      if (keep.length === 0) continue;
      links.push(l.url);
      const skip = l.files.filter((f) => !checked.has(fileId(l.url, f.key))).map((f) => f.key);
      if (skip.length) excluded[l.url] = skip;
    }
    if (links.length === 0) {
      toast("Select at least one file", "error");
      return;
    }
    setBusy("start");
    try {
      const pw = passwords
        .split("\n")
        .map((p) => p.trim())
        .filter(Boolean);
      // Only what differs from the defaults is sent: the package then follows later settings changes.
      const options: Record<string, unknown> = {};
      if (pw.length) options.passwords = pw;
      if (language && language !== defaults.language) options.language = language;
      if (autoImport !== null && autoImport !== defaults.auto_import) options.auto_import = autoImport;
      if (deleteArchives !== null && deleteArchives !== defaults.delete_archives)
        options.delete_archives = deleteArchives;
      await api.createPackage({
        name: name.trim() || undefined,
        links,
        excluded,
        ...(Object.keys(options).length ? { options } : {}),
        ...(target ? { target: { app: target.app, id: target.id } } : {}),
      });
      toast("Download started");
      setText("");
      setName("");
      setPasswords("");
      setTarget(null);
      setResult(null);
      if (window.location.search) window.history.replaceState(null, "", window.location.pathname);
      onStarted();
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(null);
    }
  }, [
    result,
    checked,
    passwords,
    language,
    autoImport,
    deleteArchives,
    defaults,
    name,
    target,
    toast,
    onStarted,
  ]);

  // Ctrl/⌘+Enter anywhere on the page: check the links, or start once they're checked.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey) || busy) return;
      e.preventDefault();
      if (result && count > 0) start();
      else resolve();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, result, count, start, resolve]);

  const toggle = (id: string) =>
    setChecked((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const setMany = (ids: string[], on: boolean) =>
    setChecked((s) => {
      const next = new Set(s);
      for (const id of ids) {
        if (on) next.add(id);
        else next.delete(id);
      }
      return next;
    });

  const effLanguage = language ?? defaults.language;
  const effAuto = autoImport ?? defaults.auto_import;
  const effDelete = deleteArchives ?? defaults.delete_archives;

  return (
    <>
      <PageHeader title="Add" lede="Paste links, check what they hold, pick where it goes, start." />
      <Step n={1} title="Links" htmlFor="links">
        <p id="links-help" className="text-mist text-sm">
          Paste anything: a forum post, a list, markdown or HTML. Every link in it is checked before anything
          downloads.
        </p>
        <textarea
          id="links"
          aria-describedby="links-help"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={6}
          spellCheck={false}
          placeholder="https://example.com/Movie.2024.1080p.mkv"
          className="field w-full resize-y px-3 py-2.5"
        />
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" onClick={resolve} disabled={!text.trim() || busy !== null}>
            {busy === "resolve" ? "Checking links…" : "Check links"}
          </Button>
          <span className="text-mist text-xs">
            <kbd className="rounded border border-rope px-1 py-px">{SHORTCUT}</kbd> checks the links, then
            starts
          </span>
        </div>
      </Step>

      {result && result.links.length > 0 && (
        <>
          <Step n={2} title={`${result.links.length} ${result.links.length === 1 ? "link" : "links"} found`}>
            {result.counts && (
              <p className="text-mist text-sm" data-testid="resolve-summary">
                {summary(result.counts)}
              </p>
            )}
            <div className="flex flex-col gap-3">
              {result.links.map((l) => {
                const usable = l.files.filter((f) => f.online).map((f) => fileId(l.url, f.key));
                const allOn = usable.length > 0 && usable.every((id) => checked.has(id));
                return (
                  <div
                    key={l.url}
                    className="rounded-lg border border-rope bg-hull"
                    data-testid="resolved-link"
                    data-plugin={l.plugin ?? ""}
                  >
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-rope border-b px-4 py-2 text-sm">
                      <HostBadge plugin={l.plugin} label={l.host_label} />
                      {l.folder && (
                        <span className="text-mist" data-testid="folder-info">
                          Folder · {l.files.length} {l.files.length === 1 ? "file" : "files"}
                        </span>
                      )}
                      <span className="min-w-0 flex-1 basis-40 truncate text-mist text-xs" title={l.url}>
                        {l.url}
                      </span>
                      {usable.length > 1 && (
                        <label className="flex cursor-pointer items-center gap-1.5 text-mist">
                          <input
                            type="checkbox"
                            checked={allOn}
                            onChange={() => setMany(usable, !allOn)}
                            className="h-4 w-4 accent-[var(--color-buoy)]"
                          />
                          All
                        </label>
                      )}
                    </div>
                    {l.files.length === 0 ? (
                      <div
                        className="flex flex-col gap-0.5 px-4 py-2.5 text-sm"
                        data-testid="resolved-link-error"
                        data-error-kind={l.error_kind ?? "error"}
                      >
                        <span className="text-flare">{errorLabel(l.error_kind)}</span>
                        {l.error && <span className="text-mist text-xs">{l.error}</span>}
                      </div>
                    ) : (
                      <ul>
                        {folderTree(l.files).map((g) => {
                          const ids = g.files.filter((f) => f.online).map((f) => fileId(l.url, f.key));
                          const on = ids.length > 0 && ids.every((id) => checked.has(id));
                          return (
                            <li key={g.folder || "."}>
                              {g.folder && (
                                <label
                                  className="flex cursor-pointer items-center gap-3 border-rope/60 border-b bg-water/40 px-4 py-1.5 text-sm"
                                  style={{ paddingLeft: `${1 + (g.depth - 1) * 1.25}rem` }}
                                  data-testid="resolved-folder"
                                >
                                  <input
                                    type="checkbox"
                                    checked={on}
                                    disabled={ids.length === 0}
                                    onChange={() => setMany(ids, !on)}
                                    aria-label={`Every file in ${g.folder}`}
                                    className="h-4 w-4 accent-[var(--color-buoy)]"
                                  />
                                  <Icon name="folder" className="h-4 w-4 text-mist" />
                                  <span className="text-mist">{g.folder}/</span>
                                </label>
                              )}
                              <ul>
                                {g.files.map((f) => {
                                  const id = fileId(l.url, f.key);
                                  return (
                                    <li
                                      key={id}
                                      className="border-rope/60 border-b px-4 py-2 text-sm last:border-b-0"
                                      style={{ paddingLeft: `${1 + g.depth * 1.25}rem` }}
                                      data-testid="resolved-file"
                                      data-online={f.online}
                                    >
                                      <label
                                        className={`flex items-center gap-3 ${f.online ? "cursor-pointer" : "cursor-not-allowed"}`}
                                      >
                                        <input
                                          type="checkbox"
                                          checked={checked.has(id)}
                                          disabled={!f.online}
                                          onChange={() => toggle(id)}
                                          className="h-4 w-4 accent-[var(--color-buoy)]"
                                        />
                                        <span
                                          className={`min-w-0 flex-1 break-all ${f.online ? "text-foam" : "text-mist"}`}
                                        >
                                          {f.name}
                                        </span>
                                        <span className="whitespace-nowrap text-right text-mist">
                                          {bytes(f.size)}
                                        </span>
                                        <span
                                          className={`whitespace-nowrap text-right text-xs ${f.online ? "text-tide" : "text-flare"}`}
                                        >
                                          {f.online ? "online" : "offline"}
                                        </span>
                                      </label>
                                      {!f.online && f.error && (
                                        <div className="mt-1 pl-7 text-flare text-xs">{f.error}</div>
                                      )}
                                    </li>
                                  );
                                })}
                              </ul>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </div>
                );
              })}
            </div>
          </Step>

          <Step n={3} title="Import into">
            <p className="text-mist text-sm">
              Optional. Pick the movie or series and ferryarr imports the files once they're downloaded.
              Without a target the package is download-only; you can set one later.
            </p>
            <TargetPicker value={target} onChange={setTarget} />
          </Step>

          <Step n={4} title="Options">
            <div className="grid gap-4 rounded-lg border border-rope bg-hull p-4 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="pkg-language" className="font-medium text-foam text-sm">
                  Language
                </label>
                <input
                  id="pkg-language"
                  list="pkg-language-list"
                  value={effLanguage}
                  onChange={(e) => setLanguage(e.target.value)}
                  className="field"
                  aria-describedby="pkg-language-help"
                />
                <datalist id="pkg-language-list">
                  {languages.map((l) => (
                    <option key={l} value={l} />
                  ))}
                </datalist>
                <p id="pkg-language-help" className="text-mist text-xs">
                  The audio language the *arr records for these files.
                </p>
              </div>
              <div className="flex flex-col gap-1.5 sm:row-span-2">
                <label htmlFor="pkg-passwords" className="font-medium text-foam text-sm">
                  Archive passwords
                </label>
                <textarea
                  id="pkg-passwords"
                  aria-describedby="pkg-passwords-help"
                  value={passwords}
                  onChange={(e) => setPasswords(e.target.value)}
                  rows={3}
                  spellCheck={false}
                  placeholder="Optional, one per line"
                  className="field w-full resize-y"
                />
                <p id="pkg-passwords-help" className="text-mist text-xs">
                  Tried before the global password list when the archives are extracted.
                </p>
              </div>
              <div className="flex flex-col gap-2.5">
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span id="opt-auto">Import automatically</span>
                  <Toggle checked={effAuto} onChange={setAutoImport} label="Import automatically" />
                </div>
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span>Delete archives after extracting</span>
                  <Toggle
                    checked={effDelete}
                    onChange={setDeleteArchives}
                    label="Delete archives after extracting"
                  />
                </div>
              </div>
            </div>
          </Step>

          <Step n={5} title="Start" htmlFor="pkg-name">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
              <div className="flex flex-1 flex-col gap-1.5">
                <label htmlFor="pkg-name" className="font-medium text-foam text-sm">
                  Package name
                </label>
                <input
                  id="pkg-name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className="field py-2"
                />
              </div>
              <Button
                variant="primary"
                className="py-2"
                onClick={start}
                disabled={count === 0 || busy !== null}
              >
                {busy === "start"
                  ? "Starting…"
                  : `Start ${count} ${count === 1 ? "file" : "files"}, ${bytes(selectedSize)}`}
              </Button>
            </div>
          </Step>
        </>
      )}
    </>
  );
}

/** One numbered step of the add flow: a rail marker on the left, its content on the right. */
function Step({
  n,
  title,
  children,
  htmlFor,
}: {
  n: number;
  title: string;
  children: ReactNode;
  htmlFor?: string;
}) {
  const heading =
    n === 1 && htmlFor ? (
      <label htmlFor={htmlFor} className="condensed font-semibold text-foam text-xl">
        {title}
      </label>
    ) : (
      <h2 className="condensed font-semibold text-foam text-xl">{title}</h2>
    );
  return (
    <section className="relative grid grid-cols-[1.75rem_minmax(0,1fr)] gap-x-3 pb-8 sm:grid-cols-[2rem_minmax(0,1fr)] sm:gap-x-4">
      <span
        aria-hidden="true"
        className="condensed flex h-7 w-7 items-center justify-center rounded-full border border-rope bg-hull font-bold text-buoy text-sm sm:h-8 sm:w-8"
      >
        {n}
      </span>
      <div className="flex min-w-0 flex-col gap-3">
        <div className="flex min-h-7 items-center sm:min-h-8">{heading}</div>
        {children}
      </div>
      <span
        aria-hidden="true"
        className="absolute top-9 bottom-1 left-3.5 w-px bg-rope sm:top-10 sm:left-4"
      />
    </section>
  );
}
