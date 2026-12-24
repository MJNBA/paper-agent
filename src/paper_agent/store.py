"""Evidence Store: SQLite + JSONL mirror (manual §3.3, §6.1).

claims are idempotent by content-hash claim_id; verdicts table is created now
and populated by the M3 Reviewer. PDFs never enter the store — only URL, hash
and short quotes (manual §10.1).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .tools.schemas import Claim, ClaimEvidence

_SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    paper_id TEXT PRIMARY KEY,
    title TEXT,
    year INTEGER,
    abs_url TEXT,
    pdf_url TEXT,
    sha256 TEXT,
    source TEXT DEFAULT 'arxiv',
    added_at TEXT
);
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    claim_type TEXT NOT NULL,
    text TEXT NOT NULL,
    url TEXT,
    page INTEGER,
    section TEXT,
    quote TEXT NOT NULL,
    confidence TEXT,
    extracted_by TEXT,
    extracted_by_extra TEXT,
    added_at TEXT
);
CREATE TABLE IF NOT EXISTS verdicts (
    claim_id TEXT NOT NULL,
    verdict TEXT NOT NULL,
    reason TEXT,
    action TEXT,
    reviewer TEXT NOT NULL,
    added_at TEXT,
    PRIMARY KEY (claim_id, reviewer)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class EvidenceStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.executescript(_SCHEMA)

    def upsert_paper(
        self,
        paper_id: str,
        abs_url: str = "",
        pdf_url: str = "",
        sha256: str | None = None,
        title: str | None = None,
        year: int | None = None,
        source: str = "arxiv",
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO papers(paper_id, title, year, abs_url, pdf_url, sha256, source, added_at)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(paper_id) DO UPDATE SET
                sha256=COALESCE(excluded.sha256, papers.sha256),
                pdf_url=COALESCE(excluded.pdf_url, papers.pdf_url),
                title=COALESCE(excluded.title, papers.title)
            """,
            (paper_id, title, year, abs_url, pdf_url, sha256, source, _now()),
        )
        self._conn.commit()

    def add_claims(self, claims: list[Claim]) -> int:
        inserted = 0
        for c in claims:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO claims
                (claim_id, paper_id, claim_type, text, url, page, section, quote,
                 confidence, extracted_by, extracted_by_extra, added_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    c.claim_id,
                    c.paper_id,
                    c.claim_type,
                    c.text,
                    c.evidence.url,
                    c.evidence.page,
                    c.evidence.section,
                    c.evidence.quote,
                    c.confidence,
                    c.extracted_by,
                    c.extracted_by_extra,
                    _now(),
                ),
            )
            inserted += cur.rowcount
        self._conn.commit()
        return inserted

    def add_verdicts(self, verdicts: list) -> int:
        """M3 Reviewer verdicts; latest verdict per (claim_id, reviewer) wins."""
        n = 0
        for v in verdicts:
            cur = self._conn.execute(
                """
                INSERT OR REPLACE INTO verdicts(claim_id, verdict, reason, action, reviewer, added_at)
                VALUES(?,?,?,?,?,?)
                """,
                (v.claim_id, v.verdict, v.reason, v.action, v.reviewer, _now()),
            )
            n += cur.rowcount
        self._conn.commit()
        return n

    def get_claims(self, paper_id: str | None = None) -> list[Claim]:
        query = (
            "SELECT claim_id, paper_id, claim_type, text, url, page, section, quote, "
            "confidence, extracted_by, extracted_by_extra FROM claims"
        )
        args: tuple = ()
        if paper_id:
            query += " WHERE paper_id=?"
            args = (paper_id,)
        rows = self._conn.execute(query, args).fetchall()
        return [
            Claim(
                claim_id=r[0],
                paper_id=r[1],
                claim_type=r[2],
                text=r[3],
                evidence=ClaimEvidence(url=r[4] or "", page=r[5], section=r[6], quote=r[7]),
                confidence=r[8],
                extracted_by=r[9],
                extracted_by_extra=r[10],
            )
            for r in rows
        ]

    def close(self) -> None:
        self._conn.close()


def write_evidence_jsonl(path: str | Path, claims: list[Claim]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for c in claims:
            fh.write(c.model_dump_json() + "\n")