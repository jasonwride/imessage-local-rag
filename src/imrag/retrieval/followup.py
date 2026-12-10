"""Follow-up questions: "and what about last summer?" after "where did Sam and I eat in Denver?".

Search and answering work on one self-contained question. So a follow-up is
first rewritten, by the answer model, into the question it stands for ("Where
did Sam and I eat last summer?"), using only the earlier questions and answers
of this exchange. The rewrite is what gets searched and answered, and the API
returns it so the page can show what was actually asked.

If the model's rewrite is unusable (not JSON, empty or too long), the
follow-up is searched together with the question before it, which keeps
names and topics without a model's help. An unreachable host is not
papered over: the caller sees it, as it would for the answer itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from imrag.llm import Generator, HostUnavailable, LLMError, generate_json

MAX_TURNS = 3  # earlier exchanges used; older ones rarely matter and only cost prompt length
MAX_ANSWER_CHARS = 400  # each earlier answer is cut to this
MAX_REWRITE_CHARS = 300

_SYSTEM = """You turn a follow-up question about the user's own text messages into one standalone \
question that can be searched on its own.

Rules:
1. Keep the follow-up's meaning. Bring in people, places, things and time periods from the earlier \
exchange only when the follow-up refers to them ("she", "there", "that trip", "what about ...").
2. If the follow-up already stands on its own, return it unchanged.
3. Do not answer it, and do not add anything the conversation did not say.
4. Write it the way the user would ask, in the same language.
Reply with JSON only."""

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"question": {"type": "string"}},
    "required": ["question"],
}


@dataclass(frozen=True)
class Turn:
    """One earlier exchange: what was asked and what came back."""

    question: str
    answer: str


def _transcript(history: list[Turn]) -> str:
    lines = []
    for turn in history[-MAX_TURNS:]:
        answer = " ".join(turn.answer.split())
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[:MAX_ANSWER_CHARS].rstrip() + "..."
        lines += [f"User: {' '.join(turn.question.split())}", f"Answer: {answer or '(nothing found)'}"]
    return "\n".join(lines)


def fallback(question: str, history: list[Turn]) -> str:
    """No model: the previous question and the follow-up together."""
    return f"{history[-1].question.strip()} {question.strip()}" if history else question


def standalone_question(generator: Generator, question: str, history: list[Turn]) -> str:
    """The follow-up `question` rewritten to stand on its own (unchanged when there is no history)."""
    if not history:
        return question
    prompt = f"Earlier in this conversation:\n{_transcript(history)}\n\nFollow-up: {question.strip()}"
    try:
        reply = generate_json(generator, prompt, _SCHEMA, system=_SYSTEM)
    except HostUnavailable:
        raise
    except LLMError:
        return fallback(question, history)
    rewritten = " ".join(str(reply.get("question", "")).split())
    if not rewritten or len(rewritten) > MAX_REWRITE_CHARS:
        return fallback(question, history)
    return rewritten
