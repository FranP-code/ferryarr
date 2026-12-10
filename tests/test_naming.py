"""Our own release-name parse: videos, samples/extras, and episode numbers."""

from __future__ import annotations

import pytest

from ferryarr.arr.naming import (
    EpisodeGuess,
    extra_reason,
    is_video,
    match_episodes,
    parse_episode,
    sample_by_size,
)
from tests.fakearr import load


@pytest.mark.parametrize(
    ("name", "season", "episodes"),
    [
        ("Superman.1941.S01E01.The.Mad.Scientist.720p.WEB-DL.Latino.mkv", 1, (1,)),
        ("show.s2e5.mkv", 2, (5,)),
        ("Show S01E01E02 Latino.mkv", 1, (1, 2)),
        ("Show.S01E01-E03.1080p.mkv", 1, (1, 2, 3)),
        ("Show.S01E01-03.1080p.mkv", 1, (1, 2, 3)),
        ("Show S03 E07 [1080p].mp4", 3, (7,)),
        ("Superman.1941.1x02.The.Mechanical.Monsters.720p.Latino.mkv", 1, (2,)),
        ("Show 2x10-11 Latino.avi", 2, (10, 11)),
        ("Serie Temporada 2 Capitulo 3 Latino.mkv", 2, (3,)),
    ],
)
def test_season_episode_forms(name: str, season: int, episodes: tuple[int, ...]) -> None:
    g = parse_episode(name)
    assert g is not None and g.season == season and g.episodes == episodes, g


@pytest.mark.parametrize(
    ("name", "absolute", "source"),
    [
        ("Superman Capitulo 3 Latino.mkv", (3,), "Capitulo N"),
        ("Superman Capítulo 12 Latino.mkv", (12,), "Capitulo N"),
        ("La Serie - Episodio 7 [Latino].mkv", (7,), "Capitulo N"),
        ("Show Episode 04 1080p.mkv", (4,), "Capitulo N"),
        ("Show Cap.15 HD.mp4", (15,), "Capitulo N"),
        ("Show - Ep 108.mkv", (108,), "Capitulo N"),
        ("Superman - 04 - Latino.mkv", (4,), "absolute"),
        ("[Fansub] One Piece 1071 [1080p][x265].mkv", (1071,), "absolute"),
        ("Show 2008 - 05 1080p x264 AAC2.0.mkv", (5,), "absolute"),
    ],
)
def test_absolute_forms(name: str, absolute: tuple[int, ...], source: str) -> None:
    g = parse_episode(name)
    assert g is not None and g.season is None and g.absolute == absolute and g.source == source, g


@pytest.mark.parametrize(
    "name",
    ["Superman bonus Latino.mkv", "Big.Buck.Bunny.2008.1080p.WEB-DL.x264.mkv", "Show 1 2 3.mkv"],
)
def test_no_episode(name: str) -> None:
    assert parse_episode(name) is None


@pytest.mark.parametrize("name", ["Show.S01E001-E100.mkv", "Show.S01E05-E02.mkv", "Show 1x01-90 Latino.mkv"])
def test_ranges_we_cant_expand_give_no_guess(name: str) -> None:
    # Only the endpoints would be sent to Sonarr and the file mislabelled: leave it for review instead.
    assert parse_episode(name) is None


def test_match_season_episode_against_the_series() -> None:
    eps = load("sonarr-episode-list")
    found = match_episodes(EpisodeGuess("SxxEyy", season=1, episodes=(1, 2)), eps)
    assert [(e["seasonNumber"], e["episodeNumber"]) for e in found] == [(1, 1), (1, 2)]
    # One missing episode of a multi-episode file: no partial match.
    assert match_episodes(EpisodeGuess("SxxEyy", season=1, episodes=(17, 18)), eps) == []


def test_match_absolute_uses_absolute_numbers() -> None:
    eps = load("sonarr-episode-list")
    (e,) = match_episodes(EpisodeGuess("absolute", absolute=(3,)), eps)
    assert (e["seasonNumber"], e["episodeNumber"], e["absoluteEpisodeNumber"]) == (1, 3, 3)
    assert match_episodes(EpisodeGuess("absolute", absolute=(99,)), eps) == []


def test_match_absolute_falls_back_to_a_single_season() -> None:
    eps = [
        {"id": 10 + n, "seasonNumber": 1, "episodeNumber": n, "absoluteEpisodeNumber": None}
        for n in range(1, 6)
    ]
    eps.append({"id": 99, "seasonNumber": 0, "episodeNumber": 1, "absoluteEpisodeNumber": None})  # specials
    (e,) = match_episodes(EpisodeGuess("Capitulo N", absolute=(4,)), eps)
    assert e["id"] == 14
    eps.append({"id": 50, "seasonNumber": 2, "episodeNumber": 1, "absoluteEpisodeNumber": None})
    assert match_episodes(EpisodeGuess("Capitulo N", absolute=(4,)), eps) == []  # ambiguous


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("Big.Buck.Bunny.2008.1080p.Sample.mkv", "sample"),
        ("Sample/movie.mkv", "extras folder"),
        ("Extras/Featurette.mkv", "extras folder"),
        ("Movie.2008.Trailer.mp4", "trailer"),
        ("Movie.2008-featurette.mkv", "featurette"),
        ("Movie.2008.Behind.The.Scenes.mkv", "behind the scenes"),
        ("Movie.2008.1080p.x264-OTHER.mkv", "-other"),
    ],
)
def test_extras_by_name(path: str, reason: str) -> None:
    got = extra_reason(path)
    assert got is not None and reason in got.lower(), got


@pytest.mark.parametrize(
    "path",
    [
        "Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv",
        "Season 1/Show.S01E01.mkv",
        "Samples.Of.Life.2010.mkv",  # "Samples" as part of a title is not "sample"
    ],
)
def test_main_videos_are_not_extras(path: str) -> None:
    assert extra_reason(path) is None


def test_sample_by_size() -> None:
    gib = 1024**3
    assert sample_by_size(50 * 1024**2, 4 * gib)  # 50 MiB next to a 4 GiB movie
    assert not sample_by_size(3 * gib, 4 * gib)
    assert not sample_by_size(800 * 1024**2, 20 * gib)  # over the cap: a real (if small) video
    assert not sample_by_size(100, 0)


def test_is_video() -> None:
    assert is_video("a.MKV") and is_video("dir/b.mp4") and is_video("c.m2ts")
    assert not is_video("readme.txt") and not is_video("movie.mkv.part") and not is_video("x.srt")
