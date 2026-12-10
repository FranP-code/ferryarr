"""Release-name helpers for the import flow: video detection, samples and extras, and our own episode
parse (used when the *arr's parse found no episodes).

Episode forms, tried in this order:

1. ``S01E02``, ``s1e2``, ``S01E01E02``, ``S01E01-E03`` (a dash between two numbers is a range)
2. ``1x02``, ``01x02-03``
3. ``Capitulo 12``, ``Capítulo 12``, ``Episodio 3``, ``Episode 3``, ``Cap 12``, ``Ep 03``, ``Chapter 4``
   (an absolute number unless a season is given too, as in ``Temporada 2 Capitulo 3``)
4. An absolute number: a lone 1-4 digit number once years, resolutions, codecs and audio tags are
   removed (``Show - 04 [1080p]``, ``[Group] Show 112``)
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import PurePosixPath

VIDEO_EXTENSIONS = frozenset(
    {
        ".mkv",
        ".mp4",
        ".m4v",
        ".avi",
        ".mov",
        ".wmv",
        ".ts",
        ".m2ts",
        ".mts",
        ".webm",
        ".mpg",
        ".mpeg",
        ".flv",
        ".vob",
        ".divx",
        ".ogm",
        ".3gp",
    }
)

# Sample/extra names. Words inside the name, Plex/*arr-style suffixes ("-trailer"), and folder names.
_EXTRA_WORDS = re.compile(
    r"(?<![a-z0-9])(sample|trailer|featurette|teaser|behind[ ._-]?the[ ._-]?scenes|deleted[ ._-]?scenes?"
    r"|making[ ._-]of)(?![a-z0-9])"
)
# The *arr apps drop files ending in these suffixes from a manual-import scan (Plex extras naming).
_EXTRA_SUFFIX = re.compile(
    r"-(trailer|sample|featurette|behindthescenes|deleted|deletedscene|interview|scene|short|other)$"
)
_EXTRA_DIRS = frozenset(
    {
        "sample",
        "samples",
        "extra",
        "extras",
        "featurette",
        "featurettes",
        "trailer",
        "trailers",
        "behind the scenes",
        "deleted scenes",
        "interviews",
        "scenes",
        "shorts",
        "other",
        "others",
    }
)
# A video this much smaller than the package's largest video is a sample, when it's also under the cap.
SAMPLE_RATIO = 0.1
SAMPLE_MAX_BYTES = 500 * 1024 * 1024


def is_video(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in VIDEO_EXTENSIONS


def _fold(text: str) -> str:
    """Lowercase ASCII (accents removed), so "Capítulo" matches "capitulo"."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def extra_reason(rel_path: str) -> str | None:
    """Why a video is a sample or an extra, judged by its name and folders; None when it's a main video."""
    p = PurePosixPath(rel_path)
    for part in p.parts[:-1]:
        if _fold(part).strip() in _EXTRA_DIRS:
            return f"in an extras folder ({part})"
    stem = _fold(p.stem)
    m = _EXTRA_WORDS.search(stem)
    if m:
        return f"named like a {m.group(1).replace('.', ' ')}"
    m = _EXTRA_SUFFIX.search(stem)
    if m:
        return f"extras suffix -{m.group(1)}"
    return None


def sample_by_size(size: int, largest: int) -> bool:
    return largest > 0 and size < largest * SAMPLE_RATIO and size < SAMPLE_MAX_BYTES


@dataclass(frozen=True)
class EpisodeGuess:
    """Our own parse. ``season``+``episodes`` for SxxEyy/1x02; ``absolute`` for absolute numbering."""

    source: str
    season: int | None = None
    episodes: tuple[int, ...] = ()
    absolute: tuple[int, ...] = field(default=())

    def describe(self) -> str:
        if self.season is not None:
            return f"S{self.season:02d}" + "".join(f"E{e:02d}" for e in self.episodes)
        return "absolute " + ", ".join(str(a) for a in self.absolute)


_SE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]?((?:e\d{1,3})(?:(?:[ ._-]?e|-e?)\d{1,3})*)(?!\d)")
_X = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})((?:-\d{2,3})*)(?![0-9])")
_WORD = re.compile(r"(?<![a-z])(?:capitulo|episodio|episode|chapter|cap|ep)(?![a-z])[ ._#:-]*(\d{1,4})(?!\d)")
_SEASON_WORD = re.compile(r"(?<![a-z])(?:temporada|season|temp|t)(?![a-z])[ ._:-]*(\d{1,2})(?!\d)")
_NOISE = re.compile(
    r"(?<![a-z0-9])(?:(?:19|20)\d{2}|\d{3,4}[pi]|[xh][ ._]?26[45]|hevc|avc|10[ ._-]?bit|8[ ._-]?bit"
    r"|[257]\.[01]|ddp?[257]\.?[01]|aac[257]?\.?[01]?|dts|ac3|web[ ._-]?dl|webrip|bluray|brrip|hdtv|dvdrip"
    r"|4k|uhd|hdr|v\d)(?![a-z0-9])"
)
_NUMBER = re.compile(r"(?<![a-z0-9])(\d{1,4})(?![a-z0-9])")


def _numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d{1,3}", text)]


MAX_RANGE = 50  # longest episode range we expand (a season pack is several files, not one)


def _expand(nums: list[int], ranged: bool) -> tuple[int, ...] | None:
    """The episode numbers of a match; ``None`` for a range we can't expand completely (backwards or
    longer than ``MAX_RANGE``): sending only its endpoints would mislabel the file."""
    if ranged and len(nums) == 2:
        if nums[1] > nums[0] and nums[1] - nums[0] < MAX_RANGE:
            return tuple(range(nums[0], nums[1] + 1))
        return None
    out: list[int] = []
    for n in nums:
        if n not in out:
            out.append(n)
    return tuple(out)


def parse_episode(name: str) -> EpisodeGuess | None:
    """Our own episode parse of a file name (with or without the extension and folders)."""
    stem = _fold(PurePosixPath(name).stem if is_video(name) else PurePosixPath(name).name)
    m = _SE.search(stem)
    if m:
        tail = m.group(2)
        ranged = bool(re.search(r"\d-e?\d", tail))
        eps = _expand(_numbers(tail), ranged)
        return EpisodeGuess("SxxEyy", season=int(m.group(1)), episodes=eps) if eps else None
    m = _X.search(stem)
    if m:
        nums = [int(m.group(2)), *_numbers(m.group(3))]
        eps = _expand(nums, bool(m.group(3)))
        return EpisodeGuess("1x02", season=int(m.group(1)), episodes=eps) if eps else None
    m = _WORD.search(stem)
    if m:
        n = int(m.group(1))
        sm = _SEASON_WORD.search(stem)
        if sm:
            return EpisodeGuess("Capitulo N", season=int(sm.group(1)), episodes=(n,))
        return EpisodeGuess("Capitulo N", absolute=(n,))
    cleaned = _NOISE.sub(" ", re.sub(r"\[[^\]]*[a-z][^\]]*\]", " ", stem))  # drop [Group] / [1080p] tags
    nums = [int(x) for x in _NUMBER.findall(cleaned) if int(x) > 0]
    if len(nums) == 1:
        return EpisodeGuess("absolute", absolute=(nums[0],))
    return None


def match_episodes(guess: EpisodeGuess, episodes: list[dict]) -> list[dict]:  # type: ignore[type-arg]
    """The series' episode records for a guess. Absolute numbers use ``absoluteEpisodeNumber``; when the
    series has none, a single regular season is assumed (common for "Capitulo N" releases)."""
    if guess.season is not None:
        wanted = set(guess.episodes)
        found = [
            e for e in episodes if e.get("seasonNumber") == guess.season and e.get("episodeNumber") in wanted
        ]
        return found if len(found) == len(wanted) else []
    by_abs = {e["absoluteEpisodeNumber"]: e for e in episodes if e.get("absoluteEpisodeNumber")}
    if by_abs:
        found = [by_abs[a] for a in guess.absolute if a in by_abs]
        return found if len(found) == len(guess.absolute) else []
    seasons = {e.get("seasonNumber") for e in episodes if (e.get("seasonNumber") or 0) > 0}
    if len(seasons) == 1:
        (season,) = seasons
        by_num = {e["episodeNumber"]: e for e in episodes if e.get("seasonNumber") == season}
        found = [by_num[a] for a in guess.absolute if a in by_num]
        return found if len(found) == len(guess.absolute) else []
    return []
