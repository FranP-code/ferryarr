"""Opt-in: download the public samples for real (pytest -m live)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ferryarr.hosts.netguard import make_client
from ferryarr.hosts.registry import build_registry
from ferryarr.selftest import Sample, load_samples

SAMPLES = load_samples(Path(__file__).parent / "sample-links.json")


@pytest.mark.live
@pytest.mark.timeout(180)
@pytest.mark.parametrize("sample", SAMPLES, ids=[s.name for s in SAMPLES])
async def test_sample(sample: Sample, tmp_path: Path) -> None:
    async with make_client(allow_private=False, timeout=30, user_agent="ferryarr-live-test") as client:
        registry = build_registry(client)
        plugin = registry.find(sample.url)
        assert plugin is not None
        (rf,) = await plugin.resolve(sample.url)
        if sample.filename:
            assert rf.name == sample.filename
        assert rf.size == sample.size
        dest = tmp_path / f"{rf.name}.part"
        await plugin.download(rf, dest, lambda _n: None)
        assert dest.stat().st_size == sample.size
