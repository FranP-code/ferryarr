from __future__ import annotations

import pytest

from ferryarr.hosts.filenames import filename_from_content_disposition, pick_filename, sanitize_filename


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ('attachment; filename="movie.mkv"', "movie.mkv"),
        ("attachment; filename=movie.mkv", "movie.mkv"),
        # RFC 5987 extended value wins over the plain one (RFC 6266 section 4.3)
        (
            "attachment; filename=\"fallback.mkv\"; filename*=UTF-8''Pel%C3%ADcula%20%C3%B1.mkv",
            "Película ñ.mkv",
        ),
        ("attachment; filename*=UTF-8''%E6%97%A5%E6%9C%AC.mp4", "日本.mp4"),
        ("attachment; filename*=utf-8'es'Se%C3%B1or.avi", "Señor.avi"),
        ("attachment; filename*=iso-8859-1''caf%E9.txt", "café.txt"),
        ('inline; filename="a b.zip"', "a b.zip"),
        ("attachment", None),
        (None, None),
    ],
)
def test_content_disposition(header: str | None, expected: str | None) -> None:
    assert filename_from_content_disposition(header) == expected


def test_pick_filename_prefers_content_disposition() -> None:
    assert pick_filename('attachment; filename="x.bin"', "https://h/y.bin", "https://h/z") == "x.bin"


def test_pick_filename_falls_back_to_final_then_original_url() -> None:
    assert pick_filename(None, "https://h/dir/Final%20Name.mkv?x=1", "https://h/orig") == "Final Name.mkv"
    assert pick_filename(None, "https://h/", "https://h/orig.bin") == "orig.bin"
    assert pick_filename(None, "https://h/", "https://h/") == "h"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "passwd"),
        ("a/b\\c.txt", "c.txt"),
        ('bad:name*?"<>|.mkv', "bad_name______.mkv"),
        ("..", "download"),
        ("", "download"),
        ("ok\x00name", "ok_name"),
    ],
)
def test_sanitize(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_truncates_long_names_keeping_extension() -> None:
    name = sanitize_filename("é" * 300 + ".mkv")
    assert name.endswith(".mkv")
    assert len(name.encode()) <= 240


def test_percent_encoded_plain_filename_and_semicolons() -> None:
    assert filename_from_content_disposition('attachment; filename="a%20b.mkv"') == "a b.mkv"
    assert filename_from_content_disposition('attachment; filename="x;y.mkv"; size=3') == "x;y.mkv"
    assert filename_from_content_disposition("attachment; FILENAME=Upper.bin") == "Upper.bin"
