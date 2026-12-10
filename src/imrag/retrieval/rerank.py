"""Optional reranking of the fused candidates with a local model.

Two kinds (`retrieval.reranker`), both off unless `retrieval.rerank = true`
and both there to be measured, not assumed (see DECISIONS.md):

  "listwise"  a chat model sees the question and the numbered candidate
              excerpts in one prompt and returns the relevant ones, best first
  "decision"  a decision model rates each excerpt separately with the
              probability that it answers the question
"""

from __future__ import annotations

from typing import Any

from imrag.llm import Generator, LLMError, Scorer, generate_json
from imrag.log import describe_error, get_logger
from imrag.retrieval.search import Hit

log = get_logger(__name__)

RERANK_PROMPT_VERSION = "v1"
_EXCERPT_CHARS = 700

_SYSTEM = (
    "You rank excerpts from a personal text-message history by how well they help answer a question. "
    "Reply with JSON only."
)
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ranking": {"type": "array", "items": {"type": "integer"}}},
    "required": ["ranking"],
}


class LLMReranker:
    def __init__(self, generator: Generator) -> None:
        self.generator = generator

    def rerank(self, question: str, hits: list[Hit]) -> list[Hit]:
        """Reorder `hits`. Falls back to the original order if the model misbehaves."""
        excerpts = "\n\n".join(
            f"[{number}]\n{hit.chunk.text[:_EXCERPT_CHARS]}" for number, hit in enumerate(hits, start=1)
        )
        prompt = (
            f"Question: {question}\n\nExcerpts:\n\n{excerpts}\n\n"
            "List the numbers of the excerpts that contain the answer or directly help answer the "
            'question, most useful first, as {"ranking": [numbers]}. Leave out excerpts that do not help.'
        )
        try:
            reply = generate_json(self.generator, prompt, _SCHEMA, system=_SYSTEM)
        except LLMError as exc:
            log.warning("rerank failed (%s); keeping fused order", describe_error(exc))
            return hits

        order: list[int] = []
        for value in reply.get("ranking", []):
            if isinstance(value, int) and 1 <= value <= len(hits) and value - 1 not in order:
                order.append(value - 1)
        # Chosen excerpts first, in the model's order; the rest keep their fused order.
        rest = [i for i in range(len(hits)) if i not in order]
        return [hits[i] for i in [*order, *rest]]


class ScoreReranker:
    def __init__(self, scorer: Scorer) -> None:
        self.scorer = scorer

    def rerank(self, question: str, hits: list[Hit]) -> list[Hit]:
        """Order `hits` by the scorer's probability. Falls back to the original order on failure."""
        try:
            scores = self.scorer.score(question, [hit.chunk.text for hit in hits])
        except LLMError as exc:
            log.warning("rerank failed (%s); keeping fused order", describe_error(exc))
            return hits
        order = sorted(range(len(hits)), key=lambda i: -scores[i])  # stable: ties keep fused order
        for i in order:
            hits[i].parts["rerank"] = round(scores[i], 4)
        return [hits[i] for i in order]
