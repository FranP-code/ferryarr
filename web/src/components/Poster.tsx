import { useState } from "react";
import { targetKind } from "../lib/format";
import type { ArrApp } from "../lib/types";
import { Icon } from "./icons";

/** A target's poster, with a lettered tile when there's none (or it fails to load). */
export function Poster({
  src,
  title,
  app,
  className = "h-16 w-11",
}: {
  src?: string | null;
  title: string;
  app: ArrApp;
  className?: string;
}) {
  const [failed, setFailed] = useState(false);
  if (src && !failed) {
    return (
      <img
        src={src}
        alt=""
        loading="lazy"
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
        className={`shrink-0 rounded-sm border border-rope object-cover ${className}`}
        data-testid="poster"
      />
    );
  }
  return (
    <span
      aria-hidden="true"
      className={`flex shrink-0 flex-col items-center justify-center gap-0.5 rounded-sm border border-rope bg-hull-2 text-mist ${className}`}
      data-testid="poster-fallback"
    >
      <Icon name={targetKind(app).icon} className="h-3.5 w-3.5" />
      <span className="condensed font-bold text-foam text-xs">{initials(title)}</span>
    </span>
  );
}

export function initials(title: string): string {
  const words = title
    .replace(/\(\d{4}\)/, "")
    .split(/\s+/)
    .filter((w) => /^[\p{L}\p{N}]/u.test(w));
  return (
    words
      .slice(0, 2)
      .map((w) => w[0]?.toUpperCase())
      .join("") || "?"
  );
}
