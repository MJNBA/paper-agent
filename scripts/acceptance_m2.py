"""M2 real acceptance (docs/plans/m2.md §6). No fabricated content anywhere.

Usage:
    uv run python scripts/acceptance_m2.py RUN_DIR_PAPER1 RUN_DIR_PAPER2

Steps:
  A. Verify EVERY stored claim of both pipeline runs against the cached PDF:
     quote is a whitespace-normalized substring of its claimed page, and the
     section matches the page->section map.
  B. Exercise the REAL LLM path (DeepSeek deepseek-flash from local .env) in
     LLM-only mode on paper 1 (existing=[] requests all five types), then run
     the same mechanical gate. In the full pipeline runs the rules covered
     all five types, so gap-filling legitimately never fired (llm_calls=0);
     this component run provides real LLM-path evidence.
  C. Stratified sample: 6 rule claims (3 per paper) + up to 4 accepted LLM
     claims. If fewer LLM claims pass the gate, adjust honestly and record.
     Writes evals/cases.jsonl (first batch) and outputs/acceptance/m2_<ts>.json.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from paper_agent import __version__
from paper_agent.config import load_limits, load_llm_config
from paper_agent.tools.extract import LLMExtractor
from paper_agent.tools.gate import apply_gate, normalize_text
from paper_agent.tools.parse import parse_pdf

ROOT = Path(__file__).resolve().parents[1]


def load_run(run_dir: Path) -> dict:
    trace = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    claims = [json.loads(line) for line in (run_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    parse_ev = next(e for e in trace if e.get("tool") == "parse_pdf")
    sha = parse_ev["args"]["sha256"]
    pdf_path = ROOT / ".cache" / "pdfs" / f"{sha}.pdf"
    parsed = parse_pdf(pdf_path, sha256=sha)
    assert parsed.error is None, f"cached PDF failed to parse: {parsed.error}"
    return {"run_dir": run_dir, "trace": trace, "claims": claims, "sha256": sha, "parsed": parsed}


def verify_claims(run: dict) -> dict:
    norm_pages = {pg.page: normalize_text(pg.text) for pg in run["parsed"].pages}
    ok, bad = 0, []
    for c in run["claims"]:
        ev = c["evidence"]
        quote = normalize_text(ev["quote"])
        page_ok = ev["page"] in norm_pages and quote in norm_pages[ev["page"]]
        sec_ok = run["parsed"].page_sections.get(ev["page"]) == ev.get("section")
        if page_ok and sec_ok:
            ok += 1
        else:
            bad.append({"claim_id": c["claim_id"], "page_ok": page_ok, "section_ok": sec_ok})
    return {"total": len(run["claims"]), "verified": ok, "bad": bad}


def pick_diverse(claims: list[dict], n: int) -> list[dict]:
    picked, seen_types = [], set()
    for c in sorted(claims, key=lambda x: x["claim_type"]):
        if c["claim_type"] not in seen_types:
            picked.append(c)
            seen_types.add(c["claim_type"])
        if len(picked) == n:
            return picked
    for c in claims:
        if c not in picked:
            picked.append(c)
        if len(picked) == n:
            break
    return picked


def main() -> int:
    load_dotenv(ROOT / ".env")
    run_dirs = [Path(a) for a in sys.argv[1:3]]
    if len(run_dirs) != 2:
        print("usage: acceptance_m2.py RUN_DIR_PAPER1 RUN_DIR_PAPER2", file=sys.stderr)
        return 2
    runs = [load_run(d) for d in run_dirs]

    # A. verify all stored claims
    verify = [verify_claims(r) for r in runs]
    for r, v in zip(runs, verify):
        print(f"[A] {r['run_dir'].name}: {v['verified']}/{v['total']} claims verified")
        if v["bad"]:
            print(f"    BAD: {v['bad']}")

    # B. real LLM-only extraction on paper 1 + same gate
    cfg = load_llm_config()
    print(f"[B] LLM config: provider={cfg.provider} model={cfg.model} enabled={cfg.enabled}")
    llm_report: dict = {"enabled": cfg.enabled, "accepted": 0, "rejected": [], "usage": None, "error": None}
    llm_accepted: list[dict] = []
    if cfg.enabled:
        r1 = runs[0]
        paper_id = r1["claims"][0]["paper_id"]
        url = r1["claims"][0]["evidence"]["url"]
        extractor = LLMExtractor(cfg, limits=load_limits())
        cands, usage, err = extractor.extract(r1["parsed"], paper_id, url, existing=[])
        gate_out = apply_gate(cands, r1["parsed"], load_limits())
        llm_accepted = [c.model_dump() for c in gate_out.accepted]
        llm_report = {
            "enabled": True,
            "candidates": len(cands),
            "accepted": len(gate_out.accepted),
            "rejected": [{"reason": r.reason, "quote_head": r.candidate.quote[:60]} for r in gate_out.rejected],
            "corrections": gate_out.corrections,
            "usage": usage,
            "error": err.model_dump() if err else None,
        }
        print(f"[B] LLM-only: {len(cands)} candidates -> {len(gate_out.accepted)} accepted, "
              f"{len(gate_out.rejected)} rejected; usage={usage}")
        for rj in gate_out.rejected:
            print(f"    rejected: {rj.reason}")

    # C. stratified sample -> evals/cases.jsonl
    rule_sample = pick_diverse(runs[0]["claims"], 3) + pick_diverse(runs[1]["claims"], 3)
    llm_sample = llm_accepted[:4]
    sample = rule_sample + llm_sample
    cases = []
    for i, c in enumerate(sample, 1):
        run = runs[0] if c in runs[0]["claims"] or c in llm_accepted else runs[1]
        cases.append({
            "case_id": f"m2-{i:03d}",
            "category": "single_paper_read",
            "check": "quote_locatable",
            "paper_id": c["paper_id"],
            "pdf_sha256": run["sha256"],
            "pdf_url": next(e["args"]["url"] for e in run["trace"] if e.get("tool") == "download_pdf"),
            "claim_id": c["claim_id"],
            "claim_type": c["claim_type"],
            "claim_text": c["text"],
            "evidence": c["evidence"],
            "extracted_by": c["extracted_by"],
        })
    cases_path = ROOT / "evals" / "cases.jsonl"
    cases_path.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases), encoding="utf-8")

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = {
        "milestone": "M2",
        "version": __version__,
        "timestamp": ts,
        "pipeline_runs": [
            {
                "run_dir": str(r["run_dir"]),
                "paper_id": r["claims"][0]["paper_id"] if r["claims"] else None,
                "sha256": r["sha256"],
                "claims": len(r["claims"]),
                "verify": v,
                "llm_calls_in_pipeline": next(
                    (e["args"].get("llm_calls") for e in r["trace"] if e.get("tool") == "extract_claims"), None
                ),
            }
            for r, v in zip(runs, verify)
        ],
        "llm_only_component_run": llm_report,
        "sample": {"rule": len(rule_sample), "llm": len(llm_sample), "total": len(cases)},
        "notes": [
            "Full-pipeline runs: rules covered all five claim types, so LLM gap-filling did not fire (llm_calls=0, by design).",
            "LLM path exercised for real via LLM-only component run on paper 1 with the same mechanical gate.",
            "GRAIL (2508.05498) abs page HTTP 200 but PDF HTTP 404 on 2026-12-23; pipeline reported http_error honestly (kept as failure sample).",
        ],
        "pass": all(v["verified"] == v["total"] for v in verify) and len(cases) >= 8,
    }
    out = ROOT / "outputs" / "acceptance" / f"m2_{ts}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[C] cases written: {len(cases)} (rule={len(rule_sample)}, llm={len(llm_sample)})")
    print(f"report: {out}")
    print("PASS" if report["pass"] else "FAIL")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())