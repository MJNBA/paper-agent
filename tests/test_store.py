"""Evidence Store contract: SQLite idempotency + JSONL mirror."""

import json

from paper_agent.store import EvidenceStore, write_evidence_jsonl
from paper_agent.tools.schemas import Claim, ClaimEvidence


def make_claim(cid="c-abc123", pid="arxiv:2502.01113"):
    return Claim(
        claim_id=cid,
        paper_id=pid,
        claim_type="contribution",
        text="t",
        evidence=ClaimEvidence(
            url="https://arxiv.org/abs/2502.01113", page=1, section="1", quote="q" * 25
        ),
        confidence="high",
        extracted_by="reader-rules@v0.2.0",
    )


def test_idempotent_insert(tmp_path):
    store = EvidenceStore(tmp_path / "e.sqlite")
    store.upsert_paper(
        paper_id="arxiv:2502.01113",
        abs_url="https://arxiv.org/abs/2502.01113",
        pdf_url="https://arxiv.org/pdf/2502.01113",
        sha256="ab" * 32,
    )
    n1 = store.add_claims([make_claim()])
    n2 = store.add_claims([make_claim()])
    assert n1 == 1
    assert n2 == 0
    got = store.get_claims("arxiv:2502.01113")
    assert len(got) == 1
    assert got[0].claim_id == "c-abc123"
    assert got[0].evidence.page == 1
    store.close()


def test_jsonl_mirror(tmp_path):
    p = tmp_path / "evidence.jsonl"
    write_evidence_jsonl(p, [make_claim(), make_claim("c-def456")])
    lines = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["evidence"]["page"] == 1
    assert lines[0]["confidence"] == "high"