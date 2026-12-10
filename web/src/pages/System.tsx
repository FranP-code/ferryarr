import { useEffect, useState } from "react";
import { PageHeader } from "../components/ui";
import { api } from "../lib/api";
import { bytes } from "../lib/format";
import type { SystemInfo } from "../lib/types";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[9rem_1fr] gap-4 px-4 py-2.5 text-sm sm:grid-cols-[12rem_1fr]">
      <dt className="text-mist">{label}</dt>
      <dd className="min-w-0 break-words text-foam">{children}</dd>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mb-8">
      <h2 className="condensed mb-2 font-semibold text-foam text-xl">{title}</h2>
      <dl className="divide-y divide-rope rounded-lg border border-rope bg-hull">{children}</dl>
    </section>
  );
}

export function SystemPage() {
  const [info, setInfo] = useState<SystemInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .system()
      .then(setInfo)
      .catch((e: Error) => setError(e.message));
  }, []);

  return (
    <>
      <PageHeader title="System" />
      {error && <p className="text-flare">Couldn't load system info: {error}</p>}
      {!info && !error && <p className="text-mist">Loading…</p>}
      {info && (
        <>
          <Section title="About">
            <Row label="Version">
              <span data-testid="system-version">{info.version}</span>
            </Row>
            <Row label="Commit">
              <span data-testid="system-commit" className="break-all">
                {info.commit}
              </span>
            </Row>
            <Row label="Built">{info.build_date}</Row>
            <Row label="Python">{info.python}</Row>
          </Section>
          <Section title="Download folder">
            <Row label="Path">{info.download_dir.path}</Row>
            <Row label="Free space">{bytes(info.download_dir.free_bytes)}</Row>
          </Section>
          <Section title="Tools">
            {Object.entries(info.tools).map(([k, v]) => (
              <Row key={k} label={k}>
                {v ?? <span className="text-mist">not installed</span>}
              </Row>
            ))}
          </Section>
          <Section title="Apps">
            {Object.entries(info.arr).map(([app, s]) => (
              <Row key={app} label={app[0]?.toUpperCase() + app.slice(1)}>
                {!s.configured ? (
                  <span className="text-mist">Not configured</span>
                ) : s.reachable ? (
                  <span className="text-tide">Connected, version {s.version}</span>
                ) : (
                  <span className="text-flare">Unreachable{s.error ? `: ${s.error}` : ""}</span>
                )}
              </Row>
            ))}
          </Section>
        </>
      )}
    </>
  );
}
