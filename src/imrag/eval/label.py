"""Interactive review of eval questions: approve, edit or reject.

THIS SHOWS REAL MESSAGE TEXT. Run it yourself in your own terminal
(`imrag eval label`), never through a cloud coding agent.

For each candidate it shows the question, the proposed answer and the
messages cited as evidence (with a little surrounding context), and asks for
one keystroke. Progress is saved after every decision, so quitting and
resuming later is safe.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from imrag.chunking.render import attachment_text, caption_texts
from imrag.eval.dataset import EvalItem, load_items, save_items, split_for
from imrag.retrieval import RagEngine
from imrag.retrieval.answer import index_caption_source

_HELP = (
    "[a]pprove  [r]eject  [e]dit question  [w] edit answer  [k]ey phrases  [s]kip  [q]uit"
)
_CONTEXT_MESSAGES = 2  # messages shown before and after the evidence


def evidence_view(
    app: sqlite3.Connection, guids: list[str], tz: ZoneInfo, my_name: str,
    *, context: int = _CONTEXT_MESSAGES, mark: bool = True, media: str | None = None,
) -> list[str]:
    """Render the evidence messages (marked with '>' when `mark`) with `context` messages around them.

    Attachments read as in the index's windows: "[photo]", or with `media` (a caption source such
    as "gemma4:12b-it-qat|v1+apple-vision|v1") what a photo shows or a voice message says.
    """
    if not guids:
        return ["  (no evidence: this question is expected to have no answer)"]
    placeholders = ",".join("?" * len(guids))
    rows = app.execute(
        f"SELECT conv_id, MIN(ts), MAX(ts) FROM messages WHERE guid IN ({placeholders}) GROUP BY conv_id",
        guids,
    ).fetchall()
    chunkable = "kind IN ('text', 'attachment')"
    lines: list[str] = []
    for conv_id, first_ts, last_ts in rows:
        title = app.execute("SELECT title FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()[0]
        # Widen the window by a few messages on each side of the evidence.
        window_start = app.execute(
            f"SELECT MIN(ts) FROM (SELECT ts FROM messages WHERE conv_id = ? AND ts < ? AND {chunkable} "
            "ORDER BY ts DESC LIMIT ?)",
            (conv_id, first_ts, context),
        ).fetchone()[0] or first_ts
        window_end = app.execute(
            f"SELECT MAX(ts) FROM (SELECT ts FROM messages WHERE conv_id = ? AND ts > ? AND {chunkable} "
            "ORDER BY ts LIMIT ?)",
            (conv_id, last_ts, context),
        ).fetchone()[0] or last_ts
        day = datetime.fromtimestamp(first_ts, tz).strftime("%a %b %-d, %Y")
        lines.append(f"  --- {title} — {day} ---")
        window = app.execute(
            "SELECT m.guid, m.ts, m.is_from_me, p.display_name, m.text, m.attachment_kinds "
            "FROM messages m LEFT JOIN people p ON p.person_id = m.sender_id "
            f"WHERE m.conv_id = ? AND m.{chunkable} AND m.ts BETWEEN ? AND ? ORDER BY m.ts, m.msg_id",
            (conv_id, window_start, window_end),
        ).fetchall()
        readings = caption_texts(app, media, [row[0] for row in window]) if media else {}
        for guid, ts, is_from_me, name, body, kinds in window:
            text = " ".join(part for part in ((body or "").strip(), attachment_text(kinds, readings.get(guid)))
                            if part) or "[attachment]"
            marker = ">" if mark and guid in guids else " "
            clock = datetime.fromtimestamp(ts, tz).strftime("%-I:%M %p")
            lines.append(f"  {marker} {clock} {my_name if is_from_me else (name or 'Unknown')}: {text}")
    return lines


def label_candidates(
    path: Path,
    engine: RagEngine,
    *,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> dict[str, int]:
    """Walk through unreviewed candidates. Returns counts of what was decided."""
    items = load_items(path)
    pending = [item for item in items if item.status == "candidate"]
    counts = {"approved": 0, "rejected": 0, "skipped": 0, "remaining": len(pending)}

    for position, item in enumerate(pending, start=1):
        while True:
            print_fn("")
            print_fn(f"=== {position}/{len(pending)}  [{item.split}]  {item.qid} ===")
            for line in evidence_view(engine.app, item.evidence_guids, engine.tz, engine.my_name,
                                      media=index_caption_source(engine.store)):
                print_fn(line)
            print_fn(f"  Q: {item.question}")
            print_fn(f"  A: {item.answer}")
            if item.must_include:
                print_fn(f"  must include: {', '.join(item.must_include)}")
            choice = input_fn(f"{_HELP}\n> ").strip().lower()[:1]

            if choice == "a":
                item.status = "approved"
                counts["approved"] += 1
            elif choice == "r":
                item.status = "rejected"
                counts["rejected"] += 1
            elif choice == "e":
                item.question = input_fn("New question: ").strip() or item.question
                continue
            elif choice == "w":
                item.answer = input_fn("New answer: ").strip() or item.answer
                continue
            elif choice == "k":
                raw = input_fn("Phrases a correct answer must contain (comma-separated, empty to clear): ")
                item.must_include = [part.strip() for part in raw.split(",") if part.strip()]
                continue
            elif choice == "s":
                counts["skipped"] += 1
            elif choice == "q":
                save_items(path, items)
                counts["remaining"] = sum(1 for i in items if i.status == "candidate")
                return counts
            else:
                continue
            break
        save_items(path, items)

    counts["remaining"] = sum(1 for i in items if i.status == "candidate")
    return counts


def add_question(
    path: Path,
    engine: RagEngine,
    *,
    test_fraction: float,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> EvalItem | None:
    """Write your own question. You pick which retrieved excerpt holds the answer
    (or none, for a question that should get "not found")."""
    question = input_fn("Question: ").strip()
    if not question:
        return None
    result = engine.search(question, top_k=8)
    for number, hit in enumerate(result.hits, start=1):
        print_fn(f"\n[{number}] " + hit.chunk.text[:600].replace("\n", "\n    "))
    raw = input_fn(
        "\nNumber of the excerpt that contains the answer "
        "(0 = the answer is not in my messages, empty = cancel): "
    ).strip()
    if not raw.isdigit() or int(raw) > len(result.hits):
        return None
    choice = int(raw)

    guids: list[str] = []
    answer = ""
    if choice:
        chunk_id = result.hits[choice - 1].chunk.chunk_id
        guids = [guid for _, guid in engine.store.chunk_messages([chunk_id])[chunk_id]]
        answer = input_fn("Correct answer (a few words): ").strip()
    digest = hashlib.sha1(question.encode()).hexdigest()[:10]
    group = f"manual:{digest}"
    item = EvalItem(
        qid=f"manual-{digest}",
        question=question,
        answer=answer,
        evidence_guids=guids,
        answerable=bool(choice),
        kind="other" if choice else "unanswerable",
        group=group,
        split=split_for(group, test_fraction),
        source="manual",
        status="approved",
    )
    items = [existing for existing in load_items(path) if existing.qid != item.qid]
    save_items(path, [*items, item])
    return item
