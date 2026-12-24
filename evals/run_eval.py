"""Evaluation CLI (manual §7.7 / §8, P0 revised engine).

Exit 0 iff every case passes AND the suite gate holds:
- >=20 cases, all five categories, all required core metrics non-null numeric;
- key-free (mechanical) mode: mechanical Reviewer fallback contract holds and
  Reviewer semantic TPR/FPR stay null (never fabricated);
- LLM-enabled mode: ``citation_mode == "semantic"`` (no Reviewer fallback into
  ``semantic_checked=False`` / mixed mode), Reviewer TPR >= 0.75 and FPR <= 0.25
  on 24 independent paraphrase pairs (thresholds fixed in docs/plans/p0.md).

Usage:
  uv run python evals/run_eval.py                 # uses .env if present (semantic if key valid)
  uv run python evals/run_eval.py --no-llm        # explicit key-free mode even if local .env exists
  uv run python evals/run_eval.py --report-out PATH --summary-out PATH
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from paper_agent.config import LLMConfig, load_limits, load_llm_config
from paper_agent.eval import EvalContext, render_summary, run_eval

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run paper-agent evaluation suite")
    parser.add_argument("--no-llm", action="store_true",
                        help="force key-free mechanical Reviewer mode (ignores local .env LLM key)")
    parser.add_argument("--report-out", default=None, help="custom report JSON output path")
    parser.add_argument("--summary-out", default=None, help="custom Markdown summary output path")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    cases = [
        json.loads(line)
        for line in (ROOT / "evals" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    llm_cfg = (LLMConfig(provider="none", model="", base_url="", enabled=False,
                         disable_reason="--no-llm requested")
               if args.no_llm else load_llm_config())
    ctx = EvalContext(root=ROOT, limits=load_limits(), llm_config=llm_cfg)
    report, passed = run_eval(cases, ctx)

    reports_dir = ROOT / "evals" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = Path(args.report_out) if args.report_out else (
        reports_dir / f"report_v{report['version']}_{report['timestamp']}.json"
    )
    summary_path = Path(args.summary_out) if args.summary_out else (ROOT / "evals" / "eval_summary.md")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary_path.write_text(render_summary(report), encoding="utf-8")

    print(f"{report['passed']}/{report['total']} cases passed | citation_mode={report['citation_mode']}")
    print("metrics:")
    for k, v in report["metrics"].items():
        print(f"  {k}: {v if v is None else round(v, 4)}")
    rm = report["reviewer_metrics"]
    print(f"reviewer_metrics: evaluated={rm['evaluated']} tpr={rm['tpr']} fpr={rm['fpr']} "
          f"tp/fn/fp/tn={rm['tp']}/{rm['fn']}/{rm['fp']}/{rm['tn']}")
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
    print(f"report: {report_path}")
    print(f"summary: {summary_path}")
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
