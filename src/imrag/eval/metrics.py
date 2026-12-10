"""Retrieval and answer metrics, plus bootstrap intervals so noise is not mistaken for progress.

Retrieval is scored per question by the rank of the first retrieved chunk
that contains a ground-truth evidence message:

    recall@k (hit rate)  share of questions whose evidence is in the top k chunks
    MRR                  mean of 1 / rank (0 when the evidence was not retrieved)
"""

from __future__ import annotations

import random
import re
from collections.abc import Sequence

_DASHES = re.compile(r"[‐-―−]")
_SPACES = re.compile(r"\s+")


def first_hit_rank(retrieved: Sequence[set[str]], evidence: set[str]) -> int | None:
    """1-based rank of the first chunk (a set of message guids) containing any evidence guid."""
    for rank, guids in enumerate(retrieved, start=1):
        if guids & evidence:
            return rank
    return None


def recall_at_k(ranks: Sequence[int | None], k: int) -> float:
    return sum(1 for rank in ranks if rank is not None and rank <= k) / len(ranks) if ranks else 0.0


def mean_reciprocal_rank(ranks: Sequence[int | None]) -> float:
    return sum(1.0 / rank for rank in ranks if rank) / len(ranks) if ranks else 0.0


def normalize_answer(text: str) -> str:
    """Lowercase, unify dashes, drop commas and extra spaces — for must_include matching."""
    text = _DASHES.sub("-", text.lower()).replace(",", "")
    return _SPACES.sub(" ", text).strip()


def contains_all(answer: str, must_include: Sequence[str]) -> bool:
    normalized = normalize_answer(answer)
    return all(normalize_answer(required) in normalized for required in must_include)


def bootstrap_ci(values: Sequence[float], *, samples: int = 2000, seed: int = 0) -> tuple[float, float]:
    """95% confidence interval for the mean of `values`."""
    if not values:
        return 0.0, 0.0
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(samples))
    return means[int(0.025 * samples)], means[int(0.975 * samples) - 1]


def paired_bootstrap(
    baseline: Sequence[float], variant: Sequence[float], *, samples: int = 2000, seed: int = 0
) -> tuple[float, float, float]:
    """Mean per-question difference (variant - baseline) with a 95% interval.

    Both runs must score the same questions in the same order. If the
    interval excludes zero, the change is unlikely to be noise.
    """
    if len(baseline) != len(variant):
        raise ValueError("paired comparison needs the same questions in both runs")
    deltas = [b - a for a, b in zip(baseline, variant, strict=True)]
    if not deltas:
        return 0.0, 0.0, 0.0
    low, high = bootstrap_ci(deltas, samples=samples, seed=seed)
    return sum(deltas) / len(deltas), low, high
