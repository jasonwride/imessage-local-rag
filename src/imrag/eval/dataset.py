"""The eval set: questions with checkable ground truth, stored as JSON lines.

One file (`data/eval/questions.jsonl`, gitignored) holds every question and
its review status:

    candidate  proposed by a local model, not yet reviewed  -> results are PROVISIONAL
    approved   reviewed by you (or generated with the synthetic fixture)
    rejected   kept so the same question is not proposed again

A second local model can review the candidates (`imrag eval review`). Its
verdicts live in their own file, `data/eval/reviews.jsonl`, so a labeling
session that is open at the same time never overwrites them. Each verdict
stores a fingerprint of the question, answer and evidence; if you edit a
question while labeling, its old verdict no longer applies. Candidates that
passed form the AUTO-REVIEWED set. Your own decision always overrides it.

Ground truth is a fact, not a summary: the messages that state the answer
(`evidence_guids`, Apple message guids, stable across re-ingestion) and
optionally `must_include` strings a correct answer has to contain.

Each question belongs to a `group` (the exchange it came from). The dev/test
split is a hash of the group, so related questions never straddle the split
and adding questions later never moves existing ones.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from imrag.config import Config

STATUSES = ("candidate", "approved", "rejected")


@dataclass
class EvalItem:
    qid: str
    question: str
    answer: str
    evidence_guids: list[str]
    answerable: bool = True
    must_include: list[str] = field(default_factory=list)
    kind: str = "who"  # who | when | group | keyword | photo | unanswerable | other
    group: str = ""
    split: str = "dev"  # dev | test
    source: str = "proposed"  # synthetic | proposed | manual
    status: str = "candidate"
    note: str = ""
    # The local reviewer's verdict ("" | "pass" | "fail"). Filled from reviews.jsonl by
    # `attach_reviews`; never written to questions.jsonl.
    review: str = ""
    reviewer: str = ""  # who gave `review` ("jury:..." for the jury); also never written


def split_for(group: str, test_fraction: float) -> str:
    """Deterministic dev/test assignment from the group id."""
    bucket = int(hashlib.sha1(group.encode()).hexdigest()[:8], 16) % 1000
    return "test" if bucket < round(test_fraction * 1000) else "dev"


def eval_set_path(cfg: Config) -> Path:
    return cfg.paths.eval_dir / "questions.jsonl"


def load_items(path: Path) -> list[EvalItem]:
    if not path.exists():
        return []
    known = set(EvalItem.__dataclass_fields__)
    items = []
    for line in path.read_text().splitlines():
        if line.strip():
            record = json.loads(line)
            items.append(EvalItem(**{k: v for k, v in record.items() if k in known and k not in ("review", "reviewer")}))
    return items


def save_items(path: Path, items: list[EvalItem]) -> None:
    """Rewrite the file atomically, so an interrupted labeling session cannot corrupt it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    lines = []
    for item in items:
        record = asdict(item)
        record.pop("review")  # verdicts live in reviews.jsonl
        record.pop("reviewer")
        lines.append(json.dumps(record, ensure_ascii=False) + "\n")
    tmp.write_text("".join(lines))
    os.replace(tmp, path)


# --- Second opinions from the local reviewer -------------------------------------------


def reviews_path(cfg: Config) -> Path:
    return cfg.paths.eval_dir / "reviews.jsonl"


def fingerprint(item: EvalItem) -> str:
    """Changes when the question, answer or evidence changes, so an old verdict stops applying."""
    payload = "|".join([item.question, item.answer, ",".join(sorted(item.evidence_guids))])
    return hashlib.sha1(payload.encode()).hexdigest()[:12]


def load_reviews(path: Path) -> dict[str, dict[str, Any]]:
    """qid -> latest verdict record."""
    if not path.exists():
        return {}
    reviews: dict[str, dict[str, Any]] = {}
    for line in path.read_text().splitlines():
        if line.strip():
            record = json.loads(line)
            reviews[record["qid"]] = record
    return reviews


def append_review(path: Path, record: dict[str, Any]) -> None:
    """Append one verdict (a later line for the same qid wins)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(json.dumps(record) + "\n")


def attach_reviews(items: list[EvalItem], reviews: dict[str, dict[str, Any]]) -> None:
    """Set `item.review` from verdicts whose fingerprint still matches the item."""
    for item in items:
        record = reviews.get(item.qid)
        current = record is not None and record.get("fingerprint") == fingerprint(item)
        item.review = record["verdict"] if record and current else ""
        item.reviewer = str(record.get("reviewer", "")) if record and current else ""


def select(
    items: list[EvalItem], split: str, *, include_candidates: bool = False, auto_reviewed: bool = False
) -> list[EvalItem]:
    """Questions to evaluate on: approved ones in `split`, plus

    - every unreviewed candidate with `include_candidates` (PROVISIONAL), or
    - the candidates the local reviewer passed with `auto_reviewed` (AUTO-REVIEWED).
    """

    def wanted(item: EvalItem) -> bool:
        if item.status == "approved":
            return True
        if item.status != "candidate":
            return False
        return include_candidates or (auto_reviewed and item.review == "pass")

    return [item for item in items if wanted(item) and (split == "all" or item.split == split)]


def describe(items: list[EvalItem]) -> dict[str, dict[str, int]]:
    """Counts by status, split and kind (no content)."""
    out: dict[str, dict[str, int]] = {
        "status": {}, "split_approved": {}, "kind_approved": {}, "source": {}, "auto_review": {},
        "reviewer_vs_jason": {},
    }
    for item in items:
        out["status"][item.status] = out["status"].get(item.status, 0) + 1
        if item.status == "candidate":
            verdict = item.review or "not reviewed"
            out["auto_review"][verdict] = out["auto_review"].get(verdict, 0) + 1
        elif item.review:  # the owner labeled it and the reviewer gave a verdict: agreement check
            key = f"jason {item.status}, reviewer {item.review}"
            out["reviewer_vs_jason"][key] = out["reviewer_vs_jason"].get(key, 0) + 1
        out["source"][item.source] = out["source"].get(item.source, 0) + 1
        if item.status == "approved":
            out["split_approved"][item.split] = out["split_approved"].get(item.split, 0) + 1
            out["kind_approved"][item.kind] = out["kind_approved"].get(item.kind, 0) + 1
    return out
