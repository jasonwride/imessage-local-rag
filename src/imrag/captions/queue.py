"""The caption queue: one short description per photo, resumable and cached.

How a run goes (the same shape as the summary queue, summarize/queue.py):

1. `plan` syncs `caption_jobs` with the media attachments in app.db, for
   this reader (model and prompt version) only: each reader has its own
   jobs, so running another reader never resets this one's progress or
   failures. Photos whose file is not on this Mac are marked `skipped` and
   counted; they become pending by themselves once ingest sees the file.
2. The worker takes pending jobs, newest message first. It hashes the file
   (once; the hash is kept on the attachment row) and looks in the cache
   (`captions`): the same picture with the same model and prompt version is
   never captioned twice.
3. Otherwise it prepares the image (captions/images.py) and asks the vision
   model. If the model host is unreachable, it waits and polls.

Stopping at any point is safe: every finished job is committed.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from imrag.captions.images import (
    ImageError,
    PreparedImage,
    prepare_audio,
    prepare_image,
    prepare_video,
)
from imrag.config import Config
from imrag.ingest.attachments import file_hash, resolve_path
from imrag.llm import Generator, HostUnavailable, LLMError, generate_json
from imrag.log import describe_error, get_logger

log = get_logger(__name__)

# Bump `[captions].prompt_version` in config.toml whenever these change.
SYSTEM = (
    "You describe pictures from a personal text-message history so that they can be found by "
    "search later. Be literal and brief. Never name or guess who a person is: describe people "
    "only by what they look like or are doing."
)
PROMPT = (
    "Describe this picture in one sentence: what it shows, with the details someone might search "
    "for later (objects, place, activity, colours, how many of something). Then copy any readable "
    "text in it exactly as written: signs, screenshots, receipts, menus, tickets, codes, prices, "
    "dates, times. Reply as JSON with two fields: \"description\" (the sentence) and \"text\" "
    "(the text you can read, or an empty string if there is none)."
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"description": {"type": "string"}, "text": {"type": "string"}},
    "required": ["description", "text"],
}
AUDIO_SYSTEM = (
    "You transcribe voice messages from a personal text-message history, word for word. "
    "Never add names or details that are not spoken."
)
AUDIO_PROMPT = (
    "Transcribe this voice message (or this part of it) exactly as spoken. Reply as JSON with one "
    "field, \"text\" (the words, or an empty string if nobody speaks)."
)
VIDEO_SOUND_PROMPT = (
    "Transcribe what people say in this sound track from a short video (or this part of it), exactly "
    "as spoken. Reply as JSON with one field, \"text\" (the words, or an empty string if nobody speaks: "
    "music, noise or silence)."
)
AUDIO_SCHEMA: dict[str, Any] = {
    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"],
}
MEDIA_KINDS = ("image", "video", "audio")
NO_SPEECH = "(no speech)"
_SPACE = re.compile(r"\s+")

Preparer = Callable[[Path, int], PreparedImage]
AudioPreparer = Callable[[Path], list[bytes]]


def cache_key(content_hash: str, model: str, prompt_version: str) -> str:
    return hashlib.sha1(f"{content_hash}|{model}|{prompt_version}".encode()).hexdigest()


def clean_caption(reply: dict[str, Any], max_chars: int) -> tuple[str, bool]:
    """Model reply -> (one-line caption, whether it contains read text). Raises LLMError if empty.

    The caption ends up inside "[photo: ...]" in window text, so it is kept to
    one line, square brackets are softened, and it is capped at `max_chars`.
    """
    def field(key: str) -> str:
        value = reply.get(key)
        text = value if isinstance(value, str) else ""
        return _SPACE.sub(" ", text).replace("[", "(").replace("]", ")").strip()

    description = field("description").rstrip(".")
    text = field("text").strip("\"'")
    if not description and not text:
        raise LLMError("model returned an empty caption")
    caption = ". ".join(part for part in (description, f"Text: {text}" if text else "") if part)
    if len(caption) > max_chars:
        caption = caption[: max_chars - 1].rstrip() + "…"
    return caption, bool(text)


@dataclass(frozen=True)
class CaptionSettings:
    prompt_version: str
    max_px: int
    max_chars: int
    max_attempts: int
    offline_retry_s: float
    kinds: tuple[str, ...] = MEDIA_KINDS
    max_transcript_chars: int = 1000
    # The sound pass: what people say in videos, kept as its own reading ("<model>|sound-<version>")
    # next to the frame's description, and shown after it as "Said: ...".
    video_sound: bool = False

    @classmethod
    def from_config(cls, cfg: Config) -> CaptionSettings:
        section = cfg.section("captions")
        video_sound = bool(section.get("video_sound", False))
        version = str(section.get("prompt_version", "v1"))
        return cls(
            prompt_version=f"sound-{version}" if video_sound else version,
            max_px=int(section.get("max_px", 1024)),
            max_chars=int(section.get("max_chars", 300)),
            max_attempts=int(section.get("max_attempts", 3)),
            offline_retry_s=float(section.get("offline_retry_s", 60)),
            kinds=tuple(k for k in section.get("kinds", MEDIA_KINDS) if k in MEDIA_KINDS),
            max_transcript_chars=int(section.get("max_transcript_chars", 1000)),
            video_sound=video_sound,
        )


class CaptionQueue:
    def __init__(
        self,
        cfg: Config,
        conn: sqlite3.Connection,
        generator: Generator,
        *,
        host_is_up: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        preparer: Preparer = prepare_image,
        video_preparer: Preparer = prepare_video,
        audio_preparer: AudioPreparer = prepare_audio,
    ) -> None:
        self.conn = conn
        self.generator = generator
        self.model = generator.spec.name
        self.settings = CaptionSettings.from_config(cfg)
        self.reader = (self.model, self.settings.prompt_version)  # whose jobs this queue works on
        self.home = cfg.paths.attachments_home
        self.host_is_up = host_is_up
        self.sleep = sleep
        self.preparer = preparer
        self.video_preparer = video_preparer
        self.audio_preparer = audio_preparer
        # Apple Vision reads pictures only; every other reader gets photos, video frames and voice.
        hears = generator.spec.backend != "apple"
        self.kinds = tuple(k for k in self.settings.kinds if hears or k != "audio")
        if self.settings.video_sound:  # the sound pass reads videos only, and only a model that hears
            self.kinds = ("video",) if hears else ()

    # -- planning -------------------------------------------------------------
    def plan(self) -> dict[str, int]:
        """Sync this reader's `caption_jobs` with the media attachments in app.db (only
        `self.kinds`). Idempotent, no model calls. Other readers' jobs are left alone,
        except that jobs of attachments that no longer exist are removed for everyone."""
        counts = {"images": 0, "new": 0, "requeued": 0, "skipped": 0, "removed": 0}
        now = int(time.time())
        with self.conn:
            jobs = {
                row[0]: row[1]
                for row in self.conn.execute(
                    "SELECT att_id, status FROM caption_jobs WHERE model = ? AND prompt_version = ?", self.reader)
            }
            for att_id, on_disk, kind in self.conn.execute(
                "SELECT att_id, on_disk, kind FROM attachments WHERE kind IN ('image', 'video', 'audio') "
                "AND is_sticker = 0"
            ).fetchall():
                if kind not in self.kinds:
                    continue
                counts["images"] += 1
                status = jobs.get(att_id)
                if status in ("done", "failed", "pending"):
                    continue  # done stays valid even if the file has since gone back to iCloud
                if on_disk != 1:
                    counts["skipped"] += 1
                    if status != "skipped":
                        self._set_job(att_id, "skipped", "not_on_disk" if on_disk == 0 else "no_path", now)
                    continue
                self._set_job(att_id, "pending", None, now)
                counts["new" if status is None else "requeued"] += 1  # requeued: downloaded since
            counts["removed"] = self.conn.execute(
                "DELETE FROM caption_jobs WHERE att_id NOT IN (SELECT att_id FROM attachments "
                "WHERE kind IN ('image', 'video', 'audio') AND is_sticker = 0)"
            ).rowcount
        return counts

    def _set_job(self, att_id: int, status: str, reason: str | None, now: int) -> None:
        self.conn.execute(
            "INSERT INTO caption_jobs (att_id, model, prompt_version, status, reason, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (att_id, model, prompt_version) DO UPDATE SET "
            "status = excluded.status, reason = excluded.reason, attempts = 0, result_key = NULL, "
            "updated_at = excluded.updated_at",
            (att_id, *self.reader, status, reason, now),
        )

    # -- running --------------------------------------------------------------
    def _next_job(self) -> sqlite3.Row | None:
        # Newest first: if the run is interrupted, recent photos are already captioned.
        row: sqlite3.Row | None = self.conn.execute(
            "SELECT j.att_id, j.attempts, a.kind, a.filename, a.content_hash, a.hashed_bytes, a.file_bytes "
            "FROM caption_jobs j JOIN attachments a USING (att_id) "
            "LEFT JOIN messages m ON m.guid = a.msg_guid "
            f"WHERE j.status = 'pending' AND j.model = ? AND j.prompt_version = ? "
            f"AND a.kind IN ({','.join('?' * len(self.kinds))}) "
            "ORDER BY m.ts DESC, j.att_id DESC LIMIT 1",
            (*self.reader, *self.kinds),
        ).fetchone()
        return row

    def _finish(self, att_id: int, status: str, reason: str | None, result_key: str | None,
                attempts: int | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE caption_jobs SET status = ?, reason = ?, result_key = ?, "
                "attempts = COALESCE(?, attempts), updated_at = ? "
                "WHERE att_id = ? AND model = ? AND prompt_version = ?",
                (status, reason, result_key, attempts, int(time.time()), att_id, *self.reader),
            )

    def _content_hash(self, job: sqlite3.Row, path: Path) -> str:
        if job["content_hash"] and job["hashed_bytes"] == job["file_bytes"]:
            return str(job["content_hash"])
        digest = file_hash(path)
        with self.conn:
            self.conn.execute(
                "UPDATE attachments SET content_hash = ?, hashed_bytes = ? WHERE att_id = ?",
                (digest, path.stat().st_size, job["att_id"]),
            )
        return digest

    def _wait_for_host(self, max_wait_s: float | None) -> None:
        """Block until the model host answers again; re-raise if `max_wait_s` runs out."""
        if self.host_is_up is None or max_wait_s == 0:
            raise HostUnavailable("model host unreachable")
        waited = 0.0
        log.warning("model host unreachable; checking again every %.0fs", self.settings.offline_retry_s)
        while not self.host_is_up():
            if max_wait_s is not None and waited >= max_wait_s:
                raise HostUnavailable("model host still unreachable")
            self.sleep(self.settings.offline_retry_s)
            waited += self.settings.offline_retry_s
        log.info("model host is back after %.0fs", waited)

    def _process(self, job: sqlite3.Row, max_wait_s: float | None) -> str:
        """Caption one photo. Returns 'done', 'cached', 'skipped', 'retry' or 'failed'."""
        att_id = int(job["att_id"])
        path = resolve_path(job["filename"], self.home)
        if path is None or not path.is_file():
            self._finish(att_id, "skipped", "not_on_disk" if path else "no_path", None)
            return "skipped"
        try:
            content_hash = self._content_hash(job, path)
        except OSError as exc:
            self._finish(att_id, "failed", f"unreadable ({type(exc).__name__})", None)
            return "failed"
        key = cache_key(content_hash, self.model, self.settings.prompt_version)
        if self.conn.execute("SELECT 1 FROM captions WHERE cache_key = ?", (key,)).fetchone():
            self._finish(att_id, "done", None, key)
            return "cached"

        if job["kind"] == "audio" or self.settings.video_sound:
            return self._transcribe(job, path, key, content_hash, max_wait_s)
        try:
            prepare = self.video_preparer if job["kind"] == "video" else self.preparer  # a video: one frame
            image = prepare(path, self.settings.max_px)
        except ImageError as exc:
            # Conversion failures do not change on a retry: fail at once.
            self._finish(att_id, "failed", f"image: {exc}", None)
            return "failed"
        while True:
            started = time.time()
            try:
                reply = generate_json(self.generator, PROMPT, SCHEMA, system=SYSTEM, images=[image.data])
                caption, has_text = clean_caption(reply, self.settings.max_chars)
                break
            except HostUnavailable:
                self._wait_for_host(max_wait_s)  # returns when the host is back, then we retry
            except LLMError as exc:
                attempts = int(job["attempts"]) + 1
                failed = attempts >= self.settings.max_attempts
                self._finish(att_id, "failed" if failed else "pending", describe_error(exc), None, attempts)
                return "failed" if failed else "retry"
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO captions (cache_key, content_hash, model, prompt_version, caption, "
                "has_text, sent_bytes, converted, seconds, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (key, content_hash, self.model, self.settings.prompt_version, caption, int(has_text),
                 len(image.data), int(image.converted), time.time() - started, int(time.time())),
            )
        self._finish(att_id, "done", None, key)
        return "done"

    def _transcribe(self, job: sqlite3.Row, path: Path, key: str, content_hash: str,
                    max_wait_s: float | None) -> str:
        """A voice message (or a video's sound track): converted to 16 kHz WAV, transcribed in
        pieces of up to 30 s, joined."""
        att_id = int(job["att_id"])
        video = job["kind"] == "video"
        try:
            pieces = self.audio_preparer(path)
        except ImageError as exc:
            if video:  # many clips have no sound track at all
                self._finish(att_id, "skipped", "no sound track", None)
                return "skipped"
            self._finish(att_id, "failed", f"audio: {exc}", None)
            return "failed"
        started = time.time()
        words: list[str] = []
        for piece in pieces:
            while True:
                try:
                    reply = generate_json(self.generator, VIDEO_SOUND_PROMPT if video else AUDIO_PROMPT,
                                          AUDIO_SCHEMA, system=AUDIO_SYSTEM, images=[piece])
                    break
                except HostUnavailable:
                    self._wait_for_host(max_wait_s)
                except LLMError as exc:
                    attempts = int(job["attempts"]) + 1
                    failed = attempts >= self.settings.max_attempts
                    self._finish(att_id, "failed" if failed else "pending", describe_error(exc), None, attempts)
                    return "failed" if failed else "retry"
            text = reply.get("text")
            words.append(_SPACE.sub(" ", text if isinstance(text, str) else "").strip())
        transcript = " ".join(w for w in words if w).replace("[", "(").replace("]", ")")
        if video and transcript:
            transcript = f"Said: {transcript}"
        cap = self.settings.max_transcript_chars
        if len(transcript) > cap:
            transcript = transcript[: cap - 1].rstrip() + "…"
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO captions (cache_key, content_hash, model, prompt_version, caption, "
                "has_text, sent_bytes, converted, seconds, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (key, content_hash, self.model, self.settings.prompt_version, transcript or NO_SPEECH,
                 int(bool(transcript)), sum(len(p) for p in pieces), 1, time.time() - started, int(time.time())),
            )
        self._finish(att_id, "done", None, key)
        return "done"

    def run(
        self,
        *,
        limit: int | None = None,
        max_wait_s: float | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        """Work through the queue. `limit` caps model calls (for a sample run).

        `max_wait_s`: how long to wait for an unreachable host. None waits
        indefinitely, 0 gives up at once (the run can simply be restarted).
        """
        started = time.time()
        plan = self.plan()
        counts = {"done": 0, "cached": 0, "skipped": 0, "retry": 0, "failed": 0}
        stopped = "finished"
        total = self._count("pending")
        try:
            while True:
                if limit is not None and counts["done"] >= limit:
                    stopped = "limit reached"
                    break
                job = self._next_job()
                if job is None:
                    break
                counts[self._process(job, max_wait_s)] += 1
                if progress:
                    progress(counts["done"] + counts["cached"], total)
        except HostUnavailable:
            stopped = "paused: model host unreachable (re-run to continue)"
        return {
            "stopped": stopped, "plan": plan, "processed": counts,
            "seconds": round(time.time() - started, 1), **self.status(),
        }

    def retry_failed(self) -> int:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE caption_jobs SET status = 'pending', attempts = 0, reason = NULL "
                "WHERE status = 'failed' AND model = ? AND prompt_version = ?", self.reader,
            )
        return cur.rowcount

    # -- reporting (aggregates only) ------------------------------------------
    def _count(self, status: str) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM caption_jobs WHERE status = ? AND model = ? AND prompt_version = ?",
            (status, *self.reader)).fetchone()[0])

    def status(self) -> dict[str, Any]:
        """Counts, failures, lengths and speed. Never caption text."""
        version = self.reader
        mine = "model = ? AND prompt_version = ?"
        jobs = {str(k): int(v) for k, v in self.conn.execute(
            f"SELECT status, COUNT(*) FROM caption_jobs WHERE {mine} GROUP BY status", version)}
        reasons = {str(k): int(v) for k, v in self.conn.execute(
            f"SELECT reason, COUNT(*) FROM caption_jobs WHERE {mine} AND status IN ('skipped', 'failed') "
            "GROUP BY reason", version)}
        lengths = sorted(row[0] for row in self.conn.execute(
            "SELECT LENGTH(caption) FROM captions WHERE model = ? AND prompt_version = ?", version))
        n, with_text, converted, seconds, sent = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(has_text), 0), COALESCE(SUM(converted), 0), "
            "COALESCE(SUM(seconds), 0), COALESCE(SUM(sent_bytes), 0) FROM captions "
            "WHERE model = ? AND prompt_version = ?", version).fetchone()
        shared = self.conn.execute(
            f"SELECT COUNT(*) - COUNT(DISTINCT result_key) FROM caption_jobs WHERE {mine} AND status = 'done'",
            version).fetchone()[0]
        avg = seconds / n if n else None
        pending = jobs.get("pending", 0)
        return {
            "model": self.model,
            "prompt_version": self.settings.prompt_version,
            "jobs": jobs,
            "skipped_or_failed_by_reason": reasons,
            "captions": {
                "count": n,
                "with_visible_text": with_text,
                "converted_with_sips": converted,
                "photos_sharing_a_caption": int(shared),  # the same picture in several messages
                "length_chars": {
                    "median": lengths[len(lengths) // 2] if lengths else None,
                    "p90": lengths[int(len(lengths) * 0.9)] if lengths else None,
                    "max": lengths[-1] if lengths else None,
                },
                "avg_kb_sent": round(sent / n / 1000, 1) if n else None,
            },
            "avg_seconds_per_photo": round(avg, 2) if avg is not None else None,
            "estimated_hours_for_pending": round(pending * avg / 3600, 2) if avg is not None else None,
        }


_DIGIT_RUN = re.compile(r"\d+")


def score_against_truth(
    conn: sqlite3.Connection, truth: dict[str, dict[str, str]], model: str, prompt_version: str
) -> dict[str, Any]:
    """How well captions match the synthetic photos' ground truth (synthetic data only).

    values_read: share of the asked-about values (a gate code, a total, a
    colour) that appear in the caption. invented_numbers: captions with a
    number that is nowhere in the picture, a cheap sign of made-up detail.
    """
    rows = conn.execute(
        "SELECT content_hash, caption FROM captions WHERE model = ? AND prompt_version = ?",
        (model, prompt_version),
    ).fetchall()
    scored = values_total = values_found = invented = 0
    for content_hash, caption in rows:
        known = truth.get(content_hash)
        if known is None:
            continue
        scored += 1
        values = [v for v in known.get("values", "").split(" | ") if v]
        values_total += len(values)
        values_found += sum(v.lower() in caption.lower() for v in values)
        allowed = set(_DIGIT_RUN.findall(known["text"] + " " + known["description"]))
        invented += bool(set(_DIGIT_RUN.findall(caption)) - allowed)
    return {
        "photos_scored": scored,
        "values_read": round(values_found / values_total, 3) if values_total else None,
        "captions_with_invented_numbers": invented,
        "invented_number_rate": round(invented / scored, 3) if scored else None,
    }
