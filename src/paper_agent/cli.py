"""Minimal command line interface.

M0 guarantees ``paper-agent --version`` and ``paper-agent info`` only.
Search / read / review subcommands arrive with M1+.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict

from . import __version__
from .config import load_limits


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paper-agent",
        description="Evidence-grounded multi-agent literature review assistant.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"paper-agent {__version__}",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("info", help="print version and configured limits")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "info":
        print(f"paper-agent {__version__}")
        for key, value in asdict(load_limits()).items():
            print(f"{key} = {value}")
    else:
        parser.print_help()
    return 0