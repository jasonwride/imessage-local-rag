"""Follow-up questions in Ask: rewritten to stand on their own, then searched (fake models only)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from imrag.config import Config
from imrag.llm import HostUnavailable
from imrag.llm.fake import FakeGenerator
from imrag.retrieval import RagEngine
from imrag.retrieval.followup import (
    MAX_REWRITE_CHARS,
    MAX_TURNS,
    Turn,
    fallback,
    standalone_question,
)

HISTORY = [Turn("Where did Sam and I eat in Denver?", "At Pine Cone Bistro, on March 3, 2024.")]


def rewriter(cfg: Config, reply: str) -> FakeGenerator:
    return FakeGenerator(cfg.model("answer"), lambda prompt, system, schema: reply)


def test_a_follow_up_is_rewritten_from_the_earlier_exchange(cfg: Config) -> None:
    generator = rewriter(cfg, json.dumps({"question": "  Where did Sam and I eat last summer? "}))
    assert standalone_question(generator, "and last summer?", HISTORY) == "Where did Sam and I eat last summer?"
    prompt = generator.prompts[0]
    assert "User: Where did Sam and I eat in Denver?" in prompt and "Answer: At Pine Cone Bistro" in prompt
    assert prompt.endswith("Follow-up: and last summer?")

    # Without history nothing is asked of the model.
    silent = rewriter(cfg, "{}")
    assert standalone_question(silent, "What is the gate code?", []) == "What is the gate code?"
    assert silent.prompts == []

    # Only the last few exchanges go in, and long answers are cut.
    long_history = [Turn(f"question {i}", "x" * 2000) for i in range(MAX_TURNS + 2)]
    standalone_question(generator, "and then?", long_history)
    assert "question 0" not in generator.prompts[-1] and f"question {MAX_TURNS + 1}" in generator.prompts[-1]
    assert "x" * 401 not in generator.prompts[-1]


@pytest.mark.parametrize("reply", ["not json", json.dumps({"question": ""}), json.dumps({"other": 1}),
                                   json.dumps({"question": "q" * (MAX_REWRITE_CHARS + 1)})])
def test_an_unusable_rewrite_falls_back_to_both_questions(cfg: Config, reply: str) -> None:
    result = standalone_question(rewriter(cfg, reply), "and last summer?", HISTORY)
    assert result == fallback("and last summer?", HISTORY) == "Where did Sam and I eat in Denver? and last summer?"


def test_an_unreachable_host_is_not_hidden(cfg: Config) -> None:
    def down(prompt: str, system: str | None, schema: dict[str, Any] | None) -> str:
        raise HostUnavailable("asleep")

    with pytest.raises(HostUnavailable):
        standalone_question(FakeGenerator(cfg.model("answer"), down), "and last summer?", HISTORY)


def scripted(rewrite: str, answered: list[str]) -> Any:
    """The answer model: rewrites when asked for a "question", otherwise records what it was asked."""

    def reply(prompt: str, system: str | None, schema: dict[str, Any] | None) -> str:
        if "question" in (schema or {}).get("properties", {}):
            return json.dumps({"question": rewrite})
        answered.append(prompt.rsplit("Question: ", 1)[-1])
        return json.dumps({"found": False, "answer": "", "citations": []})

    return reply


def test_the_engine_searches_and_answers_the_rewrite(indexed_cfg: Config) -> None:
    answered: list[str] = []
    rewrite = "What is the code for Chris's gate?"
    generator = FakeGenerator(indexed_cfg.model("answer"), scripted(rewrite, answered))
    engine = RagEngine.open(indexed_cfg, answerer=generator)
    try:
        follow_up = engine.ask("and the code?", history=HISTORY)
        plain = engine.ask("and the code?")
        searched = [h.chunk.chunk_id for h in engine.search(rewrite).hits]
    finally:
        engine.close()
    assert follow_up.question == rewrite and answered[0] == rewrite
    assert [h.chunk.chunk_id for h in follow_up.hits] == searched
    assert plain.question == "and the code?" and answered[1] == "and the code?"
    assert len(generator.prompts) == 3  # one rewrite, two answers: no rewrite without history


def test_the_api_takes_history_and_says_what_it_asked(dash_cfg: Config) -> None:
    from imrag.dashboard.api import create_app

    answered: list[str] = []
    rewrite = "Where did Sam and I eat last summer?"

    def engine(cfg: Config) -> RagEngine:
        return RagEngine.open(cfg, answerer=FakeGenerator(cfg.model("answer"), scripted(rewrite, answered)))

    client = TestClient(create_app(dash_cfg, engine_factory=engine))
    history = [{"question": t.question, "answer": t.answer} for t in HISTORY]
    reply = client.post("/api/ask", json={"question": "and last summer?", "history": history}).json()
    assert reply["asked"] == rewrite and answered == [rewrite] and reply["status"] == "not_found"
    alone = client.post("/api/ask", json={"question": "Where is the gate?"}).json()
    assert alone["asked"] == "Where is the gate?"
    too_many = [history[0]] * 11
    assert client.post("/api/ask", json={"question": "and?", "history": too_many}).status_code == 422
