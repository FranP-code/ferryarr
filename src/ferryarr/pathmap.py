"""``FERRYARR_ARR_PATH_MAP``: translate local paths to the paths the *arr apps see.

Format: ``/local/prefix:/arr/prefix``; several mappings separated by ``;`` or ``,``.
Used by the import flow (M3).
"""

from __future__ import annotations

from pathlib import PurePosixPath


def parse_path_map(spec: str) -> list[tuple[PurePosixPath, PurePosixPath]]:
    out: list[tuple[PurePosixPath, PurePosixPath]] = []
    for raw in spec.replace(",", ";").split(";"):
        raw = raw.strip()
        if not raw:
            continue
        local, sep, remote = raw.partition(":")
        if not sep or not local.startswith("/") or not remote.startswith("/"):
            raise ValueError(f"invalid ARR_PATH_MAP entry {raw!r}: expected /local/prefix:/arr/prefix")
        out.append((PurePosixPath(local), PurePosixPath(remote)))
    # longest local prefix first
    out.sort(key=lambda m: len(m[0].parts), reverse=True)
    return out


def to_arr_path(path: str, spec: str) -> str:
    p = PurePosixPath(path)
    for local, remote in parse_path_map(spec):
        if p == local or local in p.parents:
            return str(remote / p.relative_to(local))
    return str(p)
