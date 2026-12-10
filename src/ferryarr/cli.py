"""``ferryarr`` console script: ``serve`` (default) and ``selftest``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path


def apply_umask(value: str) -> None:
    os.umask(int(value, 8))


def _serve(_args: argparse.Namespace) -> int:
    import uvicorn

    from ferryarr.app import create_app
    from ferryarr.config import get_settings

    settings = get_settings()
    apply_umask(settings.umask)
    # The level is set on the handler too: the in-memory log buffer (logbuffer.py) lowers the ferryarr
    # logger to INFO, and stdout must still only show the configured level.
    stdout = logging.StreamHandler(sys.stdout)
    stdout.setLevel(settings.log_level.upper())
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[stdout],
    )
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        proxy_headers=True,
        forwarded_allow_ips="*",
        timeout_graceful_shutdown=5,
    )
    return 0


def _selftest(args: argparse.Namespace) -> int:
    from ferryarr.config import get_settings
    from ferryarr.selftest import run_selftest

    settings = get_settings()
    apply_umask(settings.umask)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    report = asyncio.run(run_selftest(settings, samples=args.samples))
    if args.json:
        print(report.to_json())  # noqa: T201 - the CLI's output
    else:
        print(report.to_text())  # noqa: T201
    return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ferryarr", description="Direct-download manager for the *arr stack"
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the web server and download engine (default)")
    st = sub.add_parser("selftest", help="check tools, sample downloads, the download dir and the *arr apps")
    st.add_argument("--json", action="store_true", help="print one JSON line")
    st.add_argument(
        "--samples", type=Path, default=None, help="sample list (default: FERRYARR_SELFTEST_SAMPLES)"
    )
    args = parser.parse_args(argv)
    if args.command == "selftest":
        return _selftest(args)
    return _serve(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
