"""Opt-in: download the public samples for real (pytest -m live), like `ferryarr selftest` does."""

from __future__ import annotations

from pathlib import Path

import pytest

from ferryarr.hosts.netguard import make_client
from ferryarr.hosts.registry import build_registry
from ferryarr.selftest import Sample, load_samples, run_sample

SAMPLES = load_samples(Path(__file__).parent / "sample-links.json")


@pytest.mark.live
@pytest.mark.timeout(660)
@pytest.mark.parametrize("sample", SAMPLES, ids=[s.name for s in SAMPLES])
async def test_sample(sample: Sample, tmp_path: Path) -> None:
    async with make_client(
        allow_private=False, timeout=30, user_agent="Mozilla/5.0 ferryarr-live-test"
    ) as client:
        registry = build_registry(client)
        assert registry.find(sample.all_urls[0]).name == sample.host  # type: ignore[union-attr]
        try:
            ok, detail = await run_sample(registry, sample, tmp_path / "dl")
        except Exception as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
    if not ok and not sample.required:
        pytest.xfail(f"optional sample failed: {detail}")
    assert ok, detail
