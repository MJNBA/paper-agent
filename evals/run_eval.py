"""M2 prototype evaluator: quote locatability (docs/plans/m2.md §6).

For each case in evals/cases.jsonl:
  - locate the cached PDF .cache/pdfs/<sha256>.pdf; if missing, re-download
    from pdf_url through PdfDownloader (public allowlist, polite interval)
  - parse and whitespace-normalize
  - PASS iff the quote is a substring of its claimed page text AND the
    section matches the page->section map

Writes evals/reports/report_v<version>_<ts>.json; exit 0 iff all cases pass.
M4 extends this prototype to the full metric suite and CI.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from paper_agent import __version__
from paper_agent.tools.download import PdfDownloader
from paper_agent.tools.gate import normalize_text
from paper_agent.tools.parse import parse_pdf

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    cases_path = ROOT / "evals" / "cases.jsonl"
    cases = [
        json.loads(line)
        for line in cases_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cache: dict = {}
    downloader: PdfDownloader | None = None
    results = []
    for case in cases:
        sha = case["pdf_sha256"]
        if sha not in cache:
            pdf_path = ROOT / ".cache" / "pdfs" / f"{sha}.pdf"
            if not pdf_path.exists():
                downloader = downloader or PdfDownloader(cache_root=ROOT / ".cache" / "pdfs")
                dl = downloader.download(case["pdf_url"])
                if dl.error is not None:
                    results.append({
                        "case_id": case["case_id"], "passed": False,
                        "reason": f"download: {dl.error.type}",
                    })
                    continue
                pdf_path = Path(dl.path)
            cache[sha] = parse_pdf(pdf_path, sha256=sha)
        parsed = cache[sha]
        if parsed.error is not None:
            results.append({
                "case_id": case["case_id"], "passed": False,
                "reason": f"parse: {parsed.error.type}",
            })
            continue
        ev = case["evidence"]
        norm_pages = {pg.page: normalize_text(pg.text) for pg in parsed.pages}
        quote = normalize_text(ev["quote"])
        page_ok = ev["page"] in norm_pages and quote in norm_pages[ev["page"]]
        section_ok = parsed.page_sections.get(ev["page"]) == ev.get("section")
        results.append({
            "case_id": case["case_id"],
            "passed": bool(page_ok and section_ok),
            "page_ok": bool(page_ok),
            "section_ok": bool(section_ok),
            "extracted_by": case.get("extracted_by"),
        })
    passed = sum(1 for r in results if r["passed"])
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = {
        "version": __version__,
        "timestamp": ts,
        "check": "quote_locatable",
        "total": len(cases),
        "passed": passed,
        "results": results,
    }
    reports_dir = ROOT / "evals" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"report_v{__version__}_{ts}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{passed}/{len(cases)} cases passed ({report_path.relative_to(ROOT)})")
    for r in results:
        if not r["passed"]:
            print(f"  FAIL {r['case_id']}: {r}")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())