"""Disk guard: refuse packages that don't fit, pause the queue when space runs low."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path


def free_bytes(path: Path) -> int:
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


@dataclass(frozen=True)
class DiskCheck:
    ok: bool
    needed: int
    free: int
    margin: int

    @property
    def message(self) -> str:
        gib = 1024**3
        return (
            f"not enough disk space: needs {self.needed / gib:.2f} GiB + {self.margin / gib:.2f} GiB margin, "
            f"{self.free / gib:.2f} GiB free"
        )


def check_space(path: Path, needed: int, margin: int) -> DiskCheck:
    free = free_bytes(path)
    return DiskCheck(ok=needed + margin <= free, needed=needed, free=free, margin=margin)
