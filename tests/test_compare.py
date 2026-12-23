"""compare_papers contract: long-form CSV, no hard cross-task metric comparison (manual §10.5)."""

import csv
import io

from paper_agent.tools.compare import compare_papers
from paper_agent.tools.schemas import Claim, ClaimEvidence, Paper


def claim(cid, ctype, text, paper_id="arxiv:2502.01113"):
    return Claim(
        claim_id=cid, paper_id=paper_id, claim_type=ctype, text=text,
        evidence=ClaimEvidence(url="https://arxiv.org/abs/2502.01113", page=1, section="1", quote=text[:60]),
        confidence="high", extracted_by="reader-rules@v0.2.0",
    )


def papers():
    return [
        Paper(paper_id="arxiv:2502.01113", title="GFM-RAG", year=2025, abs_url="https://arxiv.org/abs/2502.01113"),
        Paper(paper_id="arxiv:2410.20724", title="Simple Is Effective", year=2024, abs_url="https://arxiv.org/abs/2410.20724"),
    ]


def rows_of(result):
    return list(csv.DictReader(io.StringIO(result.csv_text)))


def test_csv_header_and_rows():
    claims = [claim("c-1", "contribution", "We propose a graph framework."),
              claim("c-2", "dataset", "We evaluate on two benchmarks.")]
    res = compare_papers(claims, papers())
    rows = rows_of(res)
    assert len(rows) == 2
    assert list(rows[0].keys()) == [
        "paper_id", "title", "year", "claim_type", "text",
        "dataset_context", "comparability", "page", "section", "quote", "url",
    ]
    assert rows[0]["title"] == "GFM-RAG"
    assert rows[0]["comparability"] == "n/a"  # non-metric rows


def test_same_dataset_metrics_comparable():
    claims = [
        claim("c-1", "metric", "Our method achieves 92.5% accuracy on HotpotQA."),
        claim("c-2", "metric", "The baseline achieves 88.0% accuracy on HotpotQA.", paper_id="arxiv:2410.20724"),
    ]
    res = compare_papers(claims, papers())
    rows = rows_of(res)
    assert all(r["dataset_context"] == "HotpotQA" for r in rows)
    assert all(r["comparability"] == "comparable" for r in rows)


def test_different_dataset_metrics_not_comparable():
    claims = [
        claim("c-1", "metric", "Our method achieves 92.5% accuracy on HotpotQA."),
        claim("c-2", "metric", "The baseline achieves 88.0% accuracy on 2WikiMultihopQA.", paper_id="arxiv:2410.20724"),
    ]
    res = compare_papers(claims, papers())
    rows = rows_of(res)
    assert all(r["comparability"] == "not_comparable" for r in rows)
    assert res.not_comparable_count == 2


def test_unknown_dataset_metric_not_comparable():
    claims = [claim("c-1", "metric", "Our method achieves 92.5% accuracy.")]
    res = compare_papers(claims, papers())
    rows = rows_of(res)
    assert rows[0]["dataset_context"] == ""
    assert rows[0]["comparability"] == "not_comparable"