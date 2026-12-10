from __future__ import annotations

from ferryarr.linkgrabber import extract_urls


def test_messy_text() -> None:
    text = """
    Pelicula (Latino) - links:
    1. [Parte 1](https://example.com/files/part1.rar) y tambien https://example.com/files/part2.rar.
    <a href="https://example.com/files/part3.rar?dl=1&amp;x=2">Parte 3</a>
    Mirror: (https://mirror.example.org/a/b_(1).mkv), otro: https://mirror.example.org/c.mkv;
    Duplicado: https://example.com/files/part1.rar!!!
    Mayúsculas: HTTPS://EXAMPLE.COM/files/part2.rar
    "https://quoted.example.net/q.zip"
    ftp://ignored.example.com/file magnet:?xt=urn:btih:abc
    https://example.com/wiki/Foo_(bar)
    <https://angle.example.com/x.7z>
    final https://trailing.example.com/file.zip…
    """
    assert extract_urls(text) == [
        "https://example.com/files/part1.rar",
        "https://example.com/files/part2.rar",
        "https://example.com/files/part3.rar?dl=1&x=2",
        "https://mirror.example.org/a/b_(1).mkv",
        "https://mirror.example.org/c.mkv",
        "https://quoted.example.net/q.zip",
        "https://example.com/wiki/Foo_(bar)",
        "https://angle.example.com/x.7z",
        "https://trailing.example.com/file.zip",
    ]


def test_html_anchor_and_text_are_deduplicated() -> None:
    text = '<a href="https://h.example/x">https://h.example/x</a>'
    assert extract_urls(text) == ["https://h.example/x"]


def test_bbcode_and_markdown_autolinks() -> None:
    text = "[url=https://a.example/1]one[/url] [url]https://a.example/2[/url] <https://a.example/3>"
    assert extract_urls(text) == ["https://a.example/1", "https://a.example/2", "https://a.example/3"]


def test_empty() -> None:
    assert extract_urls("no links here, just www.example.com and mailto:a@b.c") == []
