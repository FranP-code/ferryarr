"""Build metadata baked into the image (Docker build args become env vars)."""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass


@dataclass(frozen=True)
class BuildInfo:
    version: str
    commit: str
    build_date: str
    python: str


def build_info() -> BuildInfo:
    return BuildInfo(
        version=os.environ.get("FERRYARR_VERSION") or "0.0.0-dev",
        commit=os.environ.get("FERRYARR_COMMIT") or "unknown",
        build_date=os.environ.get("FERRYARR_BUILD_DATE") or "unknown",
        python=platform.python_version(),
    )
