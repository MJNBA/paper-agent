"""M4 evaluator CLI (manual §7.7 / §8): runs all cases, reports the seven
metrics + failure clustering, writes a versioned JSON report and eval_summary.md.

Exit 0 iff every case passes AND the suite gate holds (>=20 cases, five
categories, all seven metrics present).

CI runs key-free: citation_precision degrades to a mechanical locatability
lower bound (citation_mode=mechanical). With DEEPSEEK_API_KEY set, the Reviewer
provides semantic judging (citation_mode=semantic). Network-dependent search
cases use frozen fixtures (evals/fixtures/search/) for determinism.

Usage: uv run python evals/run_eval.py
"""

from __future__ import annotations

import json
from pathlib import Path

from dotenv import load_dotenv

from paper_agent.config import load_limits, load_llm_config
from paper_agent.eval import EvalContext, render_summary, run_eval

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    load_dotenv(ROOT / ".env")
    cases = [
        json.loads(line)
        for line in (ROOT / "evals" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ctx = EvalContext(root=ROOT, limits=load_limits(), llm_config=load_llm_config())
    report, passed = run_eval(cases, ctx)

    reports_dir = ROOT / "evals" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"report_v{report['version']}_{report['timestamp']}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = render_summary(report)
    (ROOT / "evals" / "eval_summary.md").write_text(summary, encoding="utf-8")

    print(f"{report['passed']}/{report['total']} cases passed | citation_mode={report['citation_mode']}")
    print("metrics:")
    for k, v in report["metrics"].items():
        print(f"  {k}: {v if v is None else round(v, 4)}")
    if report["failure_clusters"]:
        print("failure clusters:")
        for ft, c in report["failure_clusters"].items():
            print(f"  {ft}: {c['count']} ({', '.join(c['case_ids'][:5])})")
    for r in report["results"]:
        if not r["passed"]:
            print(f"  FAIL {r['case_id']} [{r['failure_type']}]: {r['reason']}")
    if report["suite_problems"]:
        print("suite problems:")
        for p in report["suite_problems"]:
            print(f"  {p}")
    print(f"report: {report_path.relative_to(ROOT)}")
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())