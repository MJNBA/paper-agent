"""Command line interface.

M0: --version / info. M1 adds: search / review.
Exit codes: 0 success, 2 structured tool failure (details on stderr).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .agents.single import SingleAgent
from .config import load_limits


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paper-agent",
        description="Evidence-grounded multi-agent literature review assistant.",
    )
    parser.add_argument(
        "--version", action="version", version=f"paper-agent {__version__}"
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("info", help="print version and configured limits")
    p_search = sub.add_parser("search", help="search arXiv and print top-k papers with links")
    p_search.add_argument("query")
    p_search.add_argument("--top-k", type=int, default=None)
    p_search.add_argument("--json", action="store_true", dest="as_json")
    p_review = sub.add_parser(
        "review", help="single-agent pipeline: query -> papers -> link-cited review"
    )
    p_review.add_argument("query")
    p_review.add_argument("--top-k", type=int, default=None)
    p_review.add_argument("--out", type=Path, default=Path("outputs/paper-agent"))
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "info":
        print(f"paper-agent {__version__}")
        for key, value in asdict(load_limits()).items():
            print(f"{key} = {value}")
        return 0
    if args.command == "search":
        agent = SingleAgent()
        result = agent.searcher.search(args.query, max_results=args.top_k)
        if result.error is not None:
            print(
                f"search failed: {result.error.type}: {result.error.message}",
                file=sys.stderr,
            )
            return 2
        if args.as_json:
            print(json.dumps([p.model_dump() for p in result.papers], ensure_ascii=False, indent=2))
        else:
            for i, p in enumerate(result.papers, 1):
                print(f"{i}. [{p.year}] {p.title}")
                print(f"   {p.abs_url}")
        return 0
    if args.command == "review":
        agent = SingleAgent(out_root=args.out)
        run = agent.run(args.query, top_k=args.top_k)
        print(f"run_id: {run.run_id}")
        print(f"review: {run.review_path}")
        print(f"papers: {run.papers_path}")
        print(f"trace:  {run.trace_path}")
        if run.search.error is not None:
            print(
                f"search failed: {run.search.error.type}: {run.search.error.message}",
                file=sys.stderr,
            )
            return 2
        print(f"papers found: {len(run.search.papers)}")
        return 0
    parser.print_help()
    return 0