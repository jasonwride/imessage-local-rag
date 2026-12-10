"""The summarization queue: resumable, cached, and patient with a sleeping GPU box.

How a run goes:

1. `plan_leaves` derives every leaf unit from app.db and syncs `summary_jobs`
   (new units become pending; units whose text, model or prompt version
   changed go back to pending; units that no longer exist are removed).
2. The worker takes pending jobs, most recent period first. Before calling
   the model it checks the cache (`summaries`), so nothing is ever generated
   twice for the same input, model and prompt.
3. When no leaf job is pending, `plan_dependents` creates the jobs that build
   on finished ones (month merges, conversation profiles), and the loop
   continues until nothing is left.

Stopping at any point is safe: every finished job is committed, and the next
run picks up where this one stopped. If the model host is unreachable (PC
asleep or off) the worker waits and polls until it is back.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.chunking import caption_source
from imrag.chunking.render import Conversation, load_conversations, resolve_timezone
from imrag.config import Config
from imrag.eval.metrics import contains_all
from imrag.llm import Generator, HostUnavailable, LLMError, generate_json
from imrag.log import describe_error, get_logger
from imrag.summarize import prompts
from imrag.summarize.units import SummarySettings, Unit, contact_unit, leaf_units, merge_unit

log = get_logger(__name__)

LEAF_KINDS = ("month", "month_part", "thread")
_DIGITS = re.compile(r"\d{2,}")


def digit_runs(text: str) -> set[str]:
    """Multi-digit numbers in `text` ("$1,250 at 7:30" -> {"1250", "30"}), for the faithfulness check."""
    return set(_DIGITS.findall(text.replace(",", "")))


def cache_key(kind: str, model: str, prompt_version: str, input_hash: str) -> str:
    return hashlib.sha1(f"{kind}|{model}|{prompt_version}|{input_hash}".encode()).hexdigest()


def clean_output(kind: str, reply: dict[str, Any], topics: tuple[str, ...]) -> dict[str, Any]:
    """Validate a model reply and coerce it to the documented shape. Raises LLMError if unusable."""
    def text(key: str) -> str:
        value = reply.get(key)
        return value.strip() if isinstance(value, str) else ""

    def strings(key: str, limit: int) -> list[str]:
        value = reply.get(key)
        return [str(v).strip() for v in value if str(v).strip()][:limit] if isinstance(value, list) else []

    def allowed_topics(limit: int) -> list[str]:
        known = {topic.lower(): topic for topic in topics}
        chosen = [known[t.lower()] for t in strings("topics", 10) if t.lower() in known]
        return list(dict.fromkeys(chosen))[:limit] or ["other"]

    summary = text("summary")
    if not summary:
        raise LLMError("model returned an empty summary")
    if kind == "thread":
        return {"title": text("title") or summary[:60], "summary": summary}
    if kind == "contact":
        return {"summary": summary, "recent": text("recent"), "topics": allowed_topics(5)}
    tone = text("tone").lower()
    return {
        "summary": summary,
        "highlights": strings("highlights", 5),
        "topics": allowed_topics(4),
        "tone": tone if tone in prompts.TONES else "neutral",
    }


class SummaryQueue:
    def __init__(
        self,
        cfg: Config,
        conn: sqlite3.Connection,
        generator: Generator,
        *,
        host_is_up: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        section = cfg.section("summarize")
        self.conn = conn
        self.generator = generator
        self.model = generator.spec.name
        self.tz: ZoneInfo = resolve_timezone(conn, str(cfg.section("chunking").get("timezone", "auto")))
        settings = SummarySettings.from_config(section, str(cfg.section("ingest").get("my_name", "Me")))
        if cfg.section("chunking").get("captions", False):  # summaries read photos the way windows do
            settings = replace(settings, captions=caption_source(cfg))
        self.settings = settings
        self.max_attempts = int(section.get("max_attempts", 3))
        self.offline_retry_s = float(section.get("offline_retry_s", 60))
        self.host_is_up = host_is_up
        self.sleep = sleep
        self._units: dict[tuple[str, str], Unit] = {}

    # -- planning -------------------------------------------------------------
    def _cached(self, unit: Unit) -> str | None:
        key = cache_key(unit.kind, self.model, self.settings.prompt_version, unit.input_hash)
        row = self.conn.execute("SELECT 1 FROM summaries WHERE cache_key = ?", (key,)).fetchone()
        return key if row else None

    def _upsert(self, unit: Unit) -> bool:
        """Create or refresh the job for `unit`. Returns True if it now needs the model."""
        self._units[(unit.kind, unit.unit_key)] = unit
        row = self.conn.execute(
            "SELECT input_hash, model, prompt_version, status FROM summary_jobs WHERE kind = ? AND unit_key = ?",
            (unit.kind, unit.unit_key),
        ).fetchone()
        current = (unit.input_hash, self.model, self.settings.prompt_version)
        if row is not None and tuple(row[:3]) == current and row[3] != "failed":
            return bool(row[3] == "pending")
        if row is not None and tuple(row[:3]) == current:
            return False  # failed with these exact inputs: left for `retry_failed`
        cached = self._cached(unit)
        self.conn.execute(
            "INSERT INTO summary_jobs (kind, unit_key, conv_id, period, start_ts, end_ts, n_messages, "
            "input_hash, input_chars, model, prompt_version, status, attempts, last_error, result_key, updated_at) "
            "VALUES (:kind, :unit_key, :conv_id, :period, :start_ts, :end_ts, :n_messages, :input_hash, "
            ":input_chars, :model, :prompt_version, :status, 0, NULL, :result_key, :now) "
            "ON CONFLICT(kind, unit_key) DO UPDATE SET conv_id = excluded.conv_id, period = excluded.period, "
            "start_ts = excluded.start_ts, end_ts = excluded.end_ts, n_messages = excluded.n_messages, "
            "input_hash = excluded.input_hash, input_chars = excluded.input_chars, model = excluded.model, "
            "prompt_version = excluded.prompt_version, status = excluded.status, attempts = 0, "
            "last_error = NULL, result_key = excluded.result_key, updated_at = excluded.updated_at",
            {
                "kind": unit.kind, "unit_key": unit.unit_key, "conv_id": unit.conv_id, "period": unit.period,
                "start_ts": unit.start_ts, "end_ts": unit.end_ts, "n_messages": unit.n_messages,
                "input_hash": unit.input_hash, "input_chars": len(unit.prompt), "model": self.model,
                "prompt_version": self.settings.prompt_version,
                "status": "done" if cached else "pending", "result_key": cached, "now": int(time.time()),
            },
        )
        return cached is None

    def plan_leaves(self) -> dict[str, int]:
        """Sync leaf jobs with what is in app.db. Idempotent."""
        seen: set[tuple[str, str]] = set()
        needs_model = 0
        with self.conn:
            for unit in leaf_units(self.conn, self.settings, self.tz):
                seen.add((unit.kind, unit.unit_key))
                needs_model += self._upsert(unit)
            # A month that used to fit in one prompt may now have parts (or the reverse), and
            # threads age out: drop leaf jobs whose unit is gone. Merged months are kept.
            part_months = {key.rsplit(":part:", 1)[0] for kind, key in seen if kind == "month_part"}
            removed = 0
            for job_id, kind, unit_key in self.conn.execute(
                "SELECT job_id, kind, unit_key FROM summary_jobs WHERE kind IN ('month', 'month_part', 'thread')"
            ).fetchall():
                if (kind, unit_key) in seen or (kind == "month" and unit_key in part_months):
                    continue
                self.conn.execute("DELETE FROM summary_jobs WHERE job_id = ?", (job_id,))
                removed += 1
        return {"leaf_units": len(seen), "pending": needs_model, "removed": removed}

    def _output(self, result_key: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT output FROM summaries WHERE cache_key = ?", (result_key,)).fetchone()
        return dict(json.loads(row[0]))

    def plan_dependents(self) -> int:
        """Create merge and profile jobs whose inputs are all finished. Returns how many need the model."""
        conversations: dict[int, Conversation] = {c.conv_id: c for c in load_conversations(self.conn)}
        needs_model = 0
        with self.conn:
            # Month merges: every part of the month is done.
            parts: dict[tuple[int, str], list[tuple[int, str, str | None, int, int, int]]] = {}
            for conv_id, period, unit_key, status, result_key, start_ts, end_ts, n in self.conn.execute(
                "SELECT conv_id, period, unit_key, status, result_key, start_ts, end_ts, n_messages "
                "FROM summary_jobs WHERE kind = 'month_part'"
            ):
                index = int(unit_key.rsplit(":", 1)[1])
                parts.setdefault((conv_id, period), []).append(
                    (index, status, result_key, start_ts, end_ts, n)
                )
            for (conv_id, period), rows in parts.items():
                if conv_id not in conversations or any(status != "done" for _, status, *_ in rows):
                    continue
                rows.sort()
                unit = merge_unit(
                    conversations[conv_id], period,
                    [(self._output(key or ""), start, end, n) for _, _, key, start, end, n in rows],
                    self.settings,
                )
                needs_model += self._upsert(unit)

            # Conversation profiles: every month of the conversation is done (and none is waiting on parts).
            waiting = {
                row[0] for row in self.conn.execute(
                    "SELECT DISTINCT conv_id FROM summary_jobs WHERE kind IN ('month', 'month_part') "
                    "AND status != 'done'"
                )
            }
            merged = {
                (row[0], row[1]) for row in self.conn.execute(
                    "SELECT conv_id, period FROM summary_jobs WHERE kind = 'month'"
                )
            }
            waiting |= {conv_id for conv_id, period in parts if (conv_id, period) not in merged}
            months: dict[int, list[tuple[str, dict[str, Any], int, int, int]]] = {}
            for conv_id, period, result_key, start_ts, end_ts, n in self.conn.execute(
                "SELECT conv_id, period, result_key, start_ts, end_ts, n_messages FROM summary_jobs "
                "WHERE kind = 'month' AND status = 'done' ORDER BY conv_id, period"
            ):
                if conv_id not in waiting and conv_id in conversations:
                    months.setdefault(conv_id, []).append((period, self._output(result_key), start_ts, end_ts, n))
            for conv_id, month_rows in months.items():
                needs_model += self._upsert(contact_unit(conversations[conv_id], month_rows, self.settings))
        return needs_model

    # -- running --------------------------------------------------------------
    def _next_job(self, order: str, rng: random.Random) -> sqlite3.Row | None:
        if order == "random":
            rows = self.conn.execute(
                "SELECT job_id FROM summary_jobs WHERE status = 'pending' ORDER BY job_id"
            ).fetchall()
            if not rows:
                return None
            job_id = rng.choice(rows)[0]
            chosen: sqlite3.Row | None = self.conn.execute(
                "SELECT * FROM summary_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return chosen
        # Most recent first: if the run is interrupted, the newest months are already done.
        newest: sqlite3.Row | None = self.conn.execute(
            "SELECT * FROM summary_jobs WHERE status = 'pending' "
            "ORDER BY COALESCE(period, '0000') DESC, kind, conv_id, unit_key LIMIT 1"
        ).fetchone()
        return newest

    def _wait_for_host(self, max_wait_s: float | None) -> None:
        """Block until the model host answers again; re-raise if `max_wait_s` runs out."""
        if self.host_is_up is None or max_wait_s == 0:
            raise HostUnavailable("model host unreachable")
        waited = 0.0
        log.warning("model host unreachable; checking again every %.0fs", self.offline_retry_s)
        while not self.host_is_up():
            if max_wait_s is not None and waited >= max_wait_s:
                raise HostUnavailable("model host still unreachable")
            self.sleep(self.offline_retry_s)
            waited += self.offline_retry_s
        log.info("model host is back after %.0fs", waited)

    def _process(self, job: sqlite3.Row, max_wait_s: float | None) -> str:
        """Run one job. Returns 'done', 'cached', 'retry' or 'failed'."""
        unit = self._units.get((job["kind"], job["unit_key"]))
        if unit is None:  # a dependent job left over from an earlier run: rebuild it next planning pass
            self.conn.execute("DELETE FROM summary_jobs WHERE job_id = ?", (job["job_id"],))
            self.conn.commit()
            return "retry"
        key = cache_key(unit.kind, self.model, self.settings.prompt_version, unit.input_hash)
        outcome = "cached"
        if self._cached(unit) is None:
            while True:
                started = time.time()
                try:
                    reply = generate_json(
                        self.generator, unit.prompt, unit.schema,
                        system=prompts.SYSTEM.format(me=self.settings.my_name),
                    )
                    output = clean_output(unit.kind, reply, self.settings.topics)
                    break
                except HostUnavailable:
                    self._wait_for_host(max_wait_s)  # returns when the host is back, then we retry
                except LLMError as exc:
                    attempts = job["attempts"] + 1
                    failed = attempts >= self.max_attempts
                    with self.conn:
                        self.conn.execute(
                            "UPDATE summary_jobs SET attempts = ?, status = ?, last_error = ?, updated_at = ? "
                            "WHERE job_id = ?",
                            (attempts, "failed" if failed else "pending", describe_error(exc),
                             int(time.time()), job["job_id"]),
                        )
                    return "failed" if failed else "retry"
            with self.conn:
                self.conn.execute(
                    "INSERT OR REPLACE INTO summaries (cache_key, kind, model, prompt_version, input_hash, "
                    "output, input_chars, seconds, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, unit.kind, self.model, self.settings.prompt_version, unit.input_hash,
                     json.dumps(output, ensure_ascii=False), len(unit.prompt), time.time() - started,
                     int(time.time())),
                )
            outcome = "done"
        with self.conn:
            self.conn.execute(
                "UPDATE summary_jobs SET status = 'done', result_key = ?, last_error = NULL, updated_at = ? "
                "WHERE job_id = ?",
                (key, int(time.time()), job["job_id"]),
            )
        return outcome

    def run(
        self,
        *,
        limit: int | None = None,
        order: str = "recent",
        seed: int = 0,
        max_wait_s: float | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        """Work through the queue. `limit` caps model calls (for a sample run).

        `max_wait_s`: how long to wait for an unreachable host — None waits
        indefinitely, 0 gives up at once (the run can simply be restarted).
        """
        started = time.time()
        plan = self.plan_leaves()
        rng = random.Random(seed)
        counts = {"done": 0, "cached": 0, "retry": 0, "failed": 0}
        stopped = "finished"
        try:
            while True:
                if limit is not None and counts["done"] >= limit:
                    stopped = "limit reached"
                    break
                job = self._next_job(order, rng)
                if job is None:
                    if self.plan_dependents() == 0:
                        break
                    continue
                counts[self._process(job, max_wait_s)] += 1
                if progress:
                    pending = self.conn.execute(
                        "SELECT COUNT(*) FROM summary_jobs WHERE status = 'pending'"
                    ).fetchone()[0]
                    progress(counts["done"] + counts["cached"], counts["done"] + counts["cached"] + pending)
        except HostUnavailable:
            stopped = "paused: model host unreachable (re-run to continue)"
        return {
            "stopped": stopped, "plan": plan, "processed": counts,
            "seconds": round(time.time() - started, 1), **self.status(),
        }

    def retry_failed(self) -> int:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE summary_jobs SET status = 'pending', attempts = 0, last_error = NULL WHERE status = 'failed'"
            )
        return cur.rowcount

    # -- reporting (aggregates only) ------------------------------------------
    def status(self) -> dict[str, Any]:
        jobs: dict[str, dict[str, int]] = {}
        for kind, status, n in self.conn.execute(
            "SELECT kind, status, COUNT(*) FROM summary_jobs GROUP BY kind, status"
        ):
            jobs.setdefault(kind, {})[status] = n
        pending_chars = self.conn.execute(
            "SELECT COALESCE(SUM(input_chars), 0) FROM summary_jobs WHERE status = 'pending'"
        ).fetchone()[0]
        seconds, chars, calls = self.conn.execute(
            "SELECT COALESCE(SUM(seconds), 0), COALESCE(SUM(input_chars), 0), COUNT(*) FROM summaries "
            "WHERE model = ? AND prompt_version = ?",
            (self.model, self.settings.prompt_version),
        ).fetchone()
        estimate = None
        if calls and chars:
            # Month merges and profiles are created later; they add a few percent on top.
            estimate = round(pending_chars * (seconds / chars) / 3600, 2)
        return {
            "model": self.model,
            "prompt_version": self.settings.prompt_version,
            "jobs": jobs,
            "pending_input_chars": pending_chars,
            "measured": {
                "calls": calls,
                "avg_seconds_per_call": round(seconds / calls, 2) if calls else None,
                "seconds_per_1k_input_chars": round(1000 * seconds / chars, 3) if chars else None,
            },
            "estimated_hours_for_pending": estimate,
            "failed_by_error": {
                str(k): v for k, v in self.conn.execute(
                    "SELECT last_error, COUNT(*) FROM summary_jobs WHERE status = 'failed' GROUP BY last_error"
                )
            },
        }

    def fact_coverage(self, facts: Sequence[tuple[Sequence[str], Sequence[str]]]) -> dict[str, Any]:
        """How many known facts made it into the monthly summaries.

        `facts` is [(evidence message guids, key phrases)], e.g. from approved
        eval questions. A fact counts as covered when every key phrase appears
        in the summary or highlights of the month its evidence falls in. Facts
        whose month has no finished summary are skipped. Numbers only.
        """
        months: dict[tuple[int, str], str] = {}
        for conv_id, period, raw in self.conn.execute(
            "SELECT j.conv_id, j.period, s.output FROM summary_jobs j JOIN summaries s ON s.cache_key = j.result_key "
            "WHERE j.kind = 'month' AND j.status = 'done' AND j.model = ? AND j.prompt_version = ?",
            (self.model, self.settings.prompt_version),
        ):
            output = json.loads(raw)
            months[(conv_id, period)] = " ".join([output.get("summary", ""), *output.get("highlights", [])])

        checked = covered = 0
        for guids, phrases in facts:
            if not guids or not phrases:
                continue
            row = self.conn.execute(
                f"SELECT conv_id, MIN(ts) FROM messages WHERE guid IN ({','.join('?' * len(guids))})", list(guids)
            ).fetchone()
            if row is None or row[0] is None:
                continue
            period = datetime.fromtimestamp(row[1], self.tz).strftime("%Y-%m")
            text = months.get((row[0], period))
            if text is None:
                continue
            checked += 1
            covered += contains_all(text, phrases)
        return {
            "facts_checked": checked,
            "facts_covered": covered,
            "fact_coverage": round(covered / checked, 3) if checked else None,
        }

    def quality_report(self) -> dict[str, Any]:
        """Automatic checks on finished summaries. Numbers only — no content is returned.

        `unsupported_numbers` counts summaries containing a multi-digit number
        that appears nowhere in their source text: a cheap signal of a made-up
        fact. (A date the model reformats can trip it, so read it as an upper
        bound.)
        """
        self.plan_leaves()
        rows = self.conn.execute(
            "SELECT j.kind, j.unit_key, s.output FROM summary_jobs j JOIN summaries s ON s.cache_key = j.result_key "
            "WHERE j.status = 'done' AND j.model = ? AND j.prompt_version = ?",
            (self.model, self.settings.prompt_version),
        ).fetchall()
        report: dict[str, Any] = {"summaries": len(rows), "by_kind": {}}
        checked = unsupported = 0
        lengths: list[int] = []
        topics: dict[str, int] = {}
        tones: dict[str, int] = {}
        for kind, unit_key, raw in rows:
            output = json.loads(raw)
            report["by_kind"][kind] = report["by_kind"].get(kind, 0) + 1
            written = " ".join([output.get("summary", ""), output.get("recent", ""), output.get("title", ""),
                                *output.get("highlights", [])])
            lengths.append(len(output.get("summary", "")))
            for topic in output.get("topics", []):
                topics[topic] = topics.get(topic, 0) + 1
            if "tone" in output:
                tones[output["tone"]] = tones.get(output["tone"], 0) + 1
            unit = self._units.get((kind, unit_key))
            if unit is None:
                continue
            checked += 1
            if digit_runs(written) - digit_runs(unit.prompt):
                unsupported += 1
        report.update({
            "avg_summary_chars": round(sum(lengths) / len(lengths)) if lengths else None,
            "checked_against_source": checked,
            "unsupported_numbers": unsupported,
            "unsupported_number_rate": round(unsupported / checked, 3) if checked else None,
            "topics": dict(sorted(topics.items(), key=lambda item: -item[1])),
            "tones": dict(sorted(tones.items(), key=lambda item: -item[1])),
        })
        return report
