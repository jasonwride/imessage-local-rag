"""Summarization queue: planning, caching, resuming, offline handling, dependents."""

from __future__ import annotations

import json
import re
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from imrag.config import Config
from imrag.db import open_app_db
from imrag.llm import HostUnavailable, LLMError
from imrag.llm.fake import FakeGenerator
from imrag.summarize import prompts
from imrag.summarize.queue import SummaryQueue, cache_key, clean_output, digit_runs
from imrag.summarize.units import SummarySettings, leaf_units, split_parts
from tests.test_chunking import conversation

UTC = ZoneInfo("UTC")


class Model:
    """A scripted summarizer: counts calls, can fail or go offline on demand."""

    def __init__(self) -> None:
        self.calls = 0
        self.offline_for = 0  # the host stays down for this many health checks
        self.bad_json_for = 0  # return garbage this many times
        self.invent_number = False

    def is_up(self) -> bool:
        """A health check; the host comes back after `offline_for` of them."""
        self.offline_for = max(0, self.offline_for - 1)
        return self.offline_for == 0

    def __call__(self, prompt: str, system: str | None, schema: Any) -> str:
        if self.offline_for > 0:
            raise HostUnavailable("asleep")
        self.calls += 1
        if self.bad_json_for > 0:
            self.bad_json_for -= 1
            return "sorry, I cannot do that"
        if "title" in schema["properties"]:
            return json.dumps({"title": "A short exchange", "summary": "You talked briefly."})
        if "recent" in schema["properties"]:
            return json.dumps({"summary": "You talk often.", "recent": "Lately, plans.", "topics": ["travel"]})
        number = " It cost 98765 dollars." if self.invent_number else ""
        return json.dumps({
            "summary": f"You discussed plans.{number}",
            "highlights": ["You agreed to meet."],
            "topics": ["Food", "not a real topic", "plans and logistics"],
            "tone": "ecstatic",
        })


def make_queue(cfg: Config, model: Model, **overrides: Any) -> tuple[SummaryQueue, list[float]]:
    # Small prompts and a generous "recent" window so the small fixture exercises every unit kind.
    settings = {"max_input_chars": 300, "thread_days": 365, "thread_min_messages": 2, **overrides}
    cfg = cfg.with_overrides({"summarize": settings})
    slept: list[float] = []
    queue = SummaryQueue(
        cfg, open_app_db(cfg.paths.app_db), FakeGenerator(cfg.model("summarizer"), model),
        host_is_up=model.is_up, sleep=slept.append,
    )
    return queue, slept


def job_counts(queue: SummaryQueue) -> dict[str, dict[str, int]]:
    return dict(queue.status()["jobs"])


# --- units ------------------------------------------------------------------------
def test_long_months_are_split_without_losing_messages() -> None:
    messages = conversation(120, body="a fairly ordinary message about nothing much")
    parts = split_parts(messages, UTC, 1500)
    assert len(parts) > 3
    assert [m.msg_id for part in parts for m in part] == list(range(120))
    assert all(sum(len(m.speaker) + 3 + len(m.body) for m in part) <= 1500 for part in parts)


def test_leaf_units_cover_months_and_recent_threads(cfg: Config) -> None:
    conn = open_app_db(cfg.paths.app_db)
    settings = SummarySettings.from_config(
        {"max_input_chars": 300, "min_messages": 6, "thread_days": 365, "thread_min_messages": 2}, "Me"
    )
    units = list(leaf_units(conn, settings, UTC))
    kinds = {kind: [u for u in units if u.kind == kind] for kind in ("month", "month_part", "thread")}
    assert kinds["month"] and kinds["month_part"] and kinds["thread"]
    assert len({u.unit_key for u in units}) == len(units)
    assert all(u.n_messages >= 6 for u in kinds["month"])
    assert all(len(u.prompt) < 300 + 1500 for u in units)  # body budget + instructions

    latest = conn.execute("SELECT MAX(ts) FROM messages").fetchone()[0]
    assert all(u.start_ts >= latest - 365 * 86_400 for u in kinds["thread"])
    # The same data always yields the same prompts (so the cache keys are stable).
    again = {u.unit_key: u.input_hash for u in leaf_units(conn, settings, UTC)}
    assert again == {u.unit_key: u.input_hash for u in units}
    month = kinds["month"][0]
    assert "## " in month.prompt and "Me: " in month.prompt and "plans and logistics" in month.prompt
    conn.close()


# --- output cleaning ----------------------------------------------------------------
def test_outputs_are_validated_and_coerced() -> None:
    topics = prompts.DEFAULT_TOPICS
    month = clean_output("month", {
        "summary": " You made plans. ", "highlights": ["a", "", "b", "c", "d", "e", "f"],
        "topics": ["FOOD", "astrology", "food", "travel"], "tone": "furious",
    }, topics)
    assert month == {"summary": "You made plans.", "highlights": ["a", "b", "c", "d", "e"],
                     "topics": ["food", "travel"], "tone": "neutral"}
    assert clean_output("month", {"summary": "x", "topics": "nope"}, topics)["topics"] == ["other"]
    assert clean_output("thread", {"summary": "Short chat."}, topics) == {"title": "Short chat.", "summary": "Short chat."}
    assert set(clean_output("contact", {"summary": "x", "recent": "y", "topics": []}, topics)) == {
        "summary", "recent", "topics"}
    with pytest.raises(LLMError, match="empty summary"):
        clean_output("month", {"summary": "  "}, topics)


def test_digit_runs() -> None:
    assert digit_runs("It cost $1,250 at 7:30 on March 5, 2024") == {"1250", "30", "2024"}
    assert digit_runs("no numbers, just 1 and 2") == set()


# --- the queue ----------------------------------------------------------------------
def test_full_run_builds_months_merges_profiles_and_threads(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    result = queue.run()
    assert result["stopped"] == "finished"
    jobs = job_counts(queue)
    assert set(jobs) == {"month", "month_part", "contact", "thread"}
    assert all(statuses == {"done": n} for statuses in jobs.values() for n in statuses.values())
    assert model.calls == result["processed"]["done"] == sum(n for s in jobs.values() for n in s.values())

    conn = queue.conn
    # Every long month has exactly one merged summary; every conversation with months has a profile.
    multi = {(r[0], r[1]) for r in conn.execute("SELECT conv_id, period FROM summary_jobs WHERE kind = 'month_part'")}
    months = {(r[0], r[1]) for r in conn.execute("SELECT conv_id, period FROM summary_jobs WHERE kind = 'month'")}
    assert multi and multi <= months
    with_months = {conv_id for conv_id, _ in months}
    profiles = {r[0] for r in conn.execute("SELECT conv_id FROM summary_jobs WHERE kind = 'contact'")}
    assert profiles == with_months
    # Stored outputs are clean JSON in the documented shape.
    output = json.loads(conn.execute(
        "SELECT s.output FROM summary_jobs j JOIN summaries s ON s.cache_key = j.result_key WHERE j.kind = 'month' LIMIT 1"
    ).fetchone()[0])
    assert output["topics"] == ["food", "plans and logistics"] and output["tone"] == "neutral"
    assert result["measured"]["calls"] == model.calls and result["pending_input_chars"] == 0


def test_second_run_makes_no_model_calls(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    queue.run()
    calls = model.calls
    again = queue.run()
    assert model.calls == calls
    assert again["processed"] == {"done": 0, "cached": 0, "retry": 0, "failed": 0}
    assert again["plan"]["pending"] == 0 and again["plan"]["removed"] == 0


def test_limit_gives_a_sample_and_an_estimate_then_resumes(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    sample = queue.run(limit=5, order="random", seed=1)
    assert sample["stopped"] == "limit reached" and model.calls == 5
    assert sample["measured"]["calls"] == 5
    assert sample["estimated_hours_for_pending"] is not None and sample["pending_input_chars"] > 0

    rest = queue.run()
    assert rest["stopped"] == "finished"
    total = sum(n for statuses in job_counts(queue).values() for n in statuses.values())
    assert model.calls == total  # the five sampled jobs were not repeated


def test_changing_model_or_prompt_version_requeues_and_keeps_old_results(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    queue.run()
    first_calls = model.calls
    cached_before = queue.conn.execute("SELECT COUNT(*) FROM summaries").fetchone()[0]

    bumped, _ = make_queue(cfg, model, prompt_version="v2")
    plan = bumped.plan_leaves()
    assert plan["pending"] == plan["leaf_units"] > 0  # everything is stale under the new prompt version
    bumped.run()
    assert model.calls == 2 * first_calls
    assert bumped.conn.execute("SELECT COUNT(*) FROM summaries").fetchone()[0] == 2 * cached_before
    assert {r[0] for r in bumped.conn.execute("SELECT DISTINCT prompt_version FROM summary_jobs")} == {"v2"}

    # Going back to v1 is free: every result is still in the cache.
    back, _ = make_queue(cfg, model)
    result = back.run()
    assert model.calls == 2 * first_calls
    assert result["processed"]["done"] == 0 and result["stopped"] == "finished"
    assert all(statuses == {"done": n} for statuses in job_counts(back).values() for n in statuses.values())


def test_new_messages_only_requeue_the_affected_units(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    queue.run()
    calls = model.calls
    conn = queue.conn
    conv_id, last_ts = conn.execute(
        "SELECT conv_id, MAX(ts) FROM messages WHERE kind = 'text' AND conv_id = "
        "(SELECT conv_id FROM summary_jobs WHERE kind = 'month' ORDER BY period DESC LIMIT 1)"
    ).fetchone()
    conn.execute(
        "INSERT INTO messages (guid, source_rowid, chat_rowid, conv_id, is_from_me, ts, kind, text, text_source) "
        "VALUES ('NEW-GUID', 999999, 1, ?, 1, ?, 'text', 'one more thing about dinner', 'text')",
        (conv_id, last_ts + 30),
    )
    conn.commit()

    plan = queue.plan_leaves()
    assert 1 <= plan["pending"] <= 3  # that month (and maybe its thread), nothing else
    queue.run()
    assert calls < model.calls <= calls + 5  # the changed units plus that conversation's merge/profile


def test_host_asleep_then_back(cfg: Config) -> None:
    model = Model()
    model.offline_for = 3
    queue, slept = make_queue(cfg, model, offline_retry_s=45)
    result = queue.run(limit=4)
    assert result["stopped"] == "limit reached" and model.calls == 4
    assert slept == [45.0, 45.0]  # it polled until the host answered, then carried on


def test_host_asleep_and_not_waiting_pauses_cleanly(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    queue.run(limit=3)
    model.offline_for = 10**6
    paused = queue.run(max_wait_s=0)
    assert paused["stopped"].startswith("paused") and model.calls == 3
    assert paused["jobs"]["month"].get("failed", 0) == 0  # being offline is not a job failure

    model.offline_for = 0
    assert queue.run()["stopped"] == "finished"


def test_bad_model_output_is_retried_then_marked_failed(cfg: Config) -> None:
    model = Model()
    model.bad_json_for = 2
    queue, _ = make_queue(cfg, model)
    ok = queue.run(limit=1)
    assert ok["processed"]["retry"] == 2 and ok["processed"]["done"] == 1  # third attempt succeeded

    model.bad_json_for = 10**6
    result = queue.run(limit=10**6)
    assert result["stopped"] == "finished"  # failures do not block the rest of the queue
    assert result["failed_by_error"] == {"LLMError": sum(s.get("failed", 0) for s in result["jobs"].values())}
    assert result["processed"]["failed"] > 0

    model.bad_json_for = 0
    assert queue.retry_failed() == result["processed"]["failed"]
    assert queue.run()["stopped"] == "finished"
    assert all("failed" not in statuses for statuses in job_counts(queue).values())


def test_quality_report_flags_invented_numbers_without_exposing_text(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    queue.run(limit=20)
    clean = queue.quality_report()
    assert clean["summaries"] == 20 and clean["unsupported_numbers"] == 0
    assert clean["topics"] and clean["avg_summary_chars"] > 0

    liar = Model()
    liar.invent_number = True
    other, _ = make_queue(cfg, liar, prompt_version="v9")
    other.run(limit=20)
    report = other.quality_report()
    months = report["by_kind"].get("month", 0) + report["by_kind"].get("month_part", 0)
    assert report["unsupported_numbers"] == months > 0
    assert not re.search(r"discussed|dinner|98765", json.dumps(report))


def test_cache_key_depends_on_every_input() -> None:
    base = cache_key("month", "model-a", "v1", "hash")
    assert base == cache_key("month", "model-a", "v1", "hash")
    assert len({base, cache_key("thread", "model-a", "v1", "hash"), cache_key("month", "model-b", "v1", "hash"),
                cache_key("month", "model-a", "v2", "hash"), cache_key("month", "model-a", "v1", "other")}) == 5


def test_fact_coverage_counts_facts_that_reach_the_summary(cfg: Config) -> None:
    model = Model()
    queue, _ = make_queue(cfg, model)
    queue.run()
    conn = queue.conn
    conv_id, period, key = conn.execute(
        "SELECT conv_id, period, result_key FROM summary_jobs WHERE kind = 'month' AND status = 'done' LIMIT 1"
    ).fetchone()
    in_month = [row[0] for row in conn.execute(
        "SELECT guid FROM messages WHERE conv_id = ? AND strftime('%Y-%m', ts, 'unixepoch') = ? "
        "AND kind = 'text' LIMIT 2", (conv_id, period),
    )]
    facts = [
        (in_month[:1], ["agreed to meet"]),  # the scripted model's highlight says this
        (in_month[1:], ["a detail nobody summarized"]),
        (["NO-SUCH-GUID"], ["agreed to meet"]),  # evidence not in the database: skipped
        (in_month[:1], []),  # no key phrases: skipped
    ]
    assert queue.fact_coverage(facts) == {"facts_checked": 2, "facts_covered": 1, "fact_coverage": 0.5}
    assert queue.fact_coverage([]) == {"facts_checked": 0, "facts_covered": 0, "fact_coverage": None}
