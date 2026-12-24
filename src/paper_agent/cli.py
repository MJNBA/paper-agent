"""Command line interface.

M0: --version / info. M1: search / review. M2: read (deep-read evidence chain).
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
from .config import LLMConfig, load_limits
from .graph import run_survey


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
    p_read = sub.add_parser(
        "read",
        help="deep-read a public PDF: download -> parse -> hybrid extract -> gate -> evidence store",
    )
    p_read.add_argument("target", help="arXiv id (e.g. 2502.01113) or public PDF URL")
    p_read.add_argument("--out", type=Path, default=Path("outputs/paper-agent"))
    p_read.add_argument("--db", type=Path, default=Path(".cache/evidence.sqlite"))
    p_read.add_argument(
        "--no-llm", action="store_true", help="force rules-only extraction (baseline mode)"
    )
    p_survey = sub.add_parser(
        "survey",
        help="M3 four-role pipeline: multi-source search -> read -> synthesize -> reviewer loop",
    )
    p_survey.add_argument("query")
    p_survey.add_argument("--top-k", type=int, default=None)
    p_survey.add_argument("--out", type=Path, default=Path("outputs/paper-agent"))
    p_survey.add_argument("--db", type=Path, default=Path(".cache/evidence.sqlite"))
    p_survey.add_argument(
        "--no-llm", action="store_true", help="force rules-only extraction + mechanical review"
    )
    p_serve = sub.add_parser(
        "serve",
        help="start FastAPI service (REST API + SSE + HTML demo page + /metrics)",
    )
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv()  # local .env only; never committed
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "info":
        print(f"paper-agent {__version__}")
        for key, value in asdict(load_limits()).items():
            print(f"{key} = {value}")
        return 0
    if args.command == "serve":
        import uvicorn

        from .service.api import create_app

        app = create_app()
        uvicorn.run(app, host=args.host, port=args.port)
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
    if args.command == "read":
        kwargs: dict = {"out_root": args.out, "db_path": args.db}
        if args.no_llm:
            kwargs["llm_config"] = LLMConfig(
                provider="none", model="", base_url="", enabled=False,
                disable_reason="--no-llm flag",
            )
        agent = SingleAgent(**kwargs)
        run = agent.read_paper(args.target)
        print(f"run_id: {run.run_id}")
        print(f"paper:  {run.paper_id}")
        print(f"evidence: {run.evidence_path}")
        print(f"rejected: {run.rejected_path}")
        print(f"trace:    {run.trace_path}")
        print(
            f"claims accepted: {len(run.claims)}, rejected: {len(run.rejected)}, "
            f"llm_enabled: {run.llm_enabled}"
        )
        if run.error is not None:
            print(f"read failed: {run.error.type}: {run.error.message}", file=sys.stderr)
            return 2
        return 0
    if args.command == "survey":
        kwargs: dict = {"out_root": args.out, "db_path": args.db, "top_k": args.top_k}
        if args.no_llm:
            kwargs["llm_config"] = LLMConfig(
                provider="none", model="", base_url="", enabled=False,
                disable_reason="--no-llm flag",
            )
        run = run_survey(args.query, **kwargs)
        print(f"run_id: {run.run_id}")
        for name, path in run.paths.items():
            print(f"{name}: {path}")
        print(
            f"papers: {len(run.papers)}, claims: {len(run.claims)}, demoted: {len(run.demoted)}, "
            f"rewrite_rounds: {run.rewrite_rounds}"
        )
        print(f"steps: {run.steps}, tokens_used: {run.tokens_used}, truncated: {run.truncated}")
        if run.error is not None:
            print(f"survey failed: {run.error.type}: {run.error.message}", file=sys.stderr)
            return 2
        return 0
    parser.print_help()
    return 0