"""Evidence Store (SQLite + JSONL).

Implemented in M2 (feat/m2-pdf-evidence). The record contracts are fixed in
docs/architecture.md: every claim carries paper_id / page / section / quote,
and every Reviewer verdict carries verdict / reason / action.
"""