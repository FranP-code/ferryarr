import { useMemo, useState } from "react";
import { useToast } from "../components/Toasts";
import { Button, PageHeader } from "../components/ui";
import { api } from "../lib/api";
import { bytes } from "../lib/format";
import type { ResolveResponse } from "../lib/types";

const fileId = (url: string, key: string) => `${url}\n${key}`;

export function AddPage({ onStarted }: { onStarted: () => void }) {
  const toast = useToast();
  const [text, setText] = useState(() => new URLSearchParams(window.location.search).get("links") ?? "");
  const [name, setName] = useState("");
  const [result, setResult] = useState<ResolveResponse | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"resolve" | "start" | null>(null);

  const resolve = async () => {
    setBusy("resolve");
    try {
      const r = await api.resolve(text);
      setResult(r);
      const all = new Set<string>();
      for (const l of r.links) for (const f of l.files) if (f.online) all.add(fileId(l.url, f.key));
      setChecked(all);
      const first = r.links.find((l) => l.files.length > 0)?.files[0];
      if (first && !name) setName(first.name.replace(/\.[^.]{1,5}$/, ""));
      if (r.urls.length === 0) toast("No http(s) links found in that text", "error");
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(null);
    }
  };

  const selectedSize = useMemo(() => {
    if (!result) return 0;
    let n = 0;
    for (const l of result.links)
      for (const f of l.files) if (checked.has(fileId(l.url, f.key))) n += f.size ?? 0;
    return n;
  }, [result, checked]);

  const start = async () => {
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
      await api.createPackage({ name: name.trim() || undefined, links, excluded });
      toast("Download started");
      setText("");
      setName("");
      setResult(null);
      onStarted();
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setBusy(null);
    }
  };

  const toggle = (id: string) =>
    setChecked((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const count = checked.size;

  return (
    <>
      <PageHeader title="Add" />
      <section className="flex flex-col gap-3">
        <label htmlFor="links" className="font-semibold text-foam">
          Links
        </label>
        <p id="links-help" className="-mt-2 text-mist text-sm">
          Paste anything: a forum post, a list, markdown or HTML. Every link in it is checked before anything
          downloads.
        </p>
        <textarea
          id="links"
          aria-describedby="links-help"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && text.trim()) resolve();
          }}
          rows={7}
          spellCheck={false}
          placeholder="https://example.com/Movie.2024.1080p.mkv"
          className="w-full resize-y rounded-md border border-rope bg-hull px-3 py-2.5 text-foam text-sm placeholder:text-mist/60 focus:border-buoy focus:outline-none"
        />
        <div>
          <Button variant="primary" onClick={resolve} disabled={!text.trim() || busy !== null}>
            {busy === "resolve" ? "Checking links…" : "Check links"}
          </Button>
        </div>
      </section>

      {result && result.links.length > 0 && (
        <section className="mt-8" aria-label="Found files">
          <h2 className="condensed mb-3 font-semibold text-foam text-xl">
            {result.links.length} {result.links.length === 1 ? "link" : "links"} found
          </h2>
          <ul className="divide-y divide-rope rounded-lg border border-rope bg-hull">
            {result.links.map((l) =>
              l.files.length === 0 ? (
                <li
                  key={l.url}
                  className="flex flex-wrap items-center gap-x-3 px-4 py-2.5 text-sm"
                  data-testid="resolved-link-error"
                >
                  <span className="min-w-0 flex-1 truncate text-mist">{l.url}</span>
                  <span className="text-flare">{l.error ?? "offline"}</span>
                </li>
              ) : (
                l.files.map((f) => {
                  const id = fileId(l.url, f.key);
                  return (
                    <li key={id} className="px-4 py-2.5 text-sm" data-testid="resolved-file">
                      <label className="flex cursor-pointer items-center gap-3">
                        <input
                          type="checkbox"
                          checked={checked.has(id)}
                          disabled={!f.online}
                          onChange={() => toggle(id)}
                          className="h-4 w-4 accent-[var(--color-buoy)]"
                        />
                        <span className="min-w-0 flex-1 truncate text-foam">
                          {f.rel_path && <span className="text-mist">{f.rel_path}/</span>}
                          {f.name}
                        </span>
                        <span className="hidden text-mist sm:inline">{f.host}</span>
                        <span className="w-20 text-right text-mist">{bytes(f.size)}</span>
                        <span className={`w-14 text-right ${f.online ? "text-tide" : "text-flare"}`}>
                          {f.online ? "online" : "offline"}
                        </span>
                      </label>
                    </li>
                  );
                })
              ),
            )}
          </ul>

          <div className="mt-6 flex flex-col gap-3 sm:flex-row sm:items-end">
            <div className="flex flex-1 flex-col gap-1.5">
              <label htmlFor="pkg-name" className="font-semibold text-foam text-sm">
                Package name
              </label>
              <input
                id="pkg-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="rounded-md border border-rope bg-hull px-3 py-2 text-foam text-sm focus:border-buoy focus:outline-none"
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
        </section>
      )}
    </>
  );
}
