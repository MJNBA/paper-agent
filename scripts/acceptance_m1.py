"""M1 live acceptance (manual §7.4).

Runs the same query twice against the real arXiv API, requires exactly 5
papers each run, then checks every abs link is reachable. Writes a JSON
report under outputs/acceptance/ (gitignored) and prints a summary.

Usage:
    uv run python scripts/acceptance_m1.py ["query"]

Exit codes: 0 pass, 1 fail. Failures are reported as-is, never fabricated.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from paper_agent.tools.search import ArxivSearcher

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_COUNT = 5
LINK_CHECK_INTERVAL_S = 2.0  # be polite to arxiv.org (website, not API)


def main() -> int:
    query = sys.argv[1] if len(sys.argv) > 1 else "graph retrieval augmented generation"
    searcher = ArxivSearcher()
    report: dict = {
        "query": query,
        "ts": datetime.now(timezone.utc).isoformat(),
        "expected_count": EXPECTED_COUNT,
        "runs": [],
        "links": [],
        "pass": False,
    }
    ok = True
    papers_for_links = []
    for i in (1, 2):
        res = searcher.search(query)
        report["runs"].append(
            {
                "run": i,
                "count": len(res.papers),
                "attempts": res.attempts,
                "error": res.error.model_dump() if res.error else None,
                "paper_ids": [p.paper_id for p in res.papers],
            }
        )
        print(
            f"run {i}: {len(res.papers)} papers, attempts={res.attempts}, "
            f"error={res.error.type if res.error else None}"
        )
        if res.error is not None or len(res.papers) != EXPECTED_COUNT:
            ok = False
        if res.papers:
            papers_for_links = res.papers

    with httpx.Client(
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": "paper-agent-acceptance/0.1 (+https://github.com/MJNBA/paper-agent)"},
    ) as client:
        for p in papers_for_links:
            try:
                r = client.get(p.abs_url)
                rec = {"url": p.abs_url, "status": r.status_code, "reachable": r.status_code < 400}
            except httpx.HTTPError as exc:
                rec = {"url": p.abs_url, "status": None, "reachable": False, "error": str(exc)}
            report["links"].append(rec)
            print(f"link {rec.get('status')}: {rec['url']}")
            if not rec["reachable"]:
                ok = False
            time.sleep(LINK_CHECK_INTERVAL_S)

    report["pass"] = ok
    out = ROOT / "outputs" / "acceptance" / f"m1_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"report: {out}")
    print("ACCEPTANCE:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())