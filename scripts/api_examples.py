"""Print one trimmed example response for every API endpoint, from synthetic data only.

Keeps the examples in HANDOFF.md honest. Two ways to run it:

    python scripts/api_examples.py
        Uses data/synthetic/ as it is, i.e. with whatever your real local models
        produced there (`imrag --synthetic refresh` first).

    python scripts/api_examples.py --stand-in
        Needs no model host at all. Builds a throwaway copy of the synthetic
        dataset in a temp directory with scripted stand-ins for every model, so
        each endpoint returns a fully populated response. Field names, types
        and numbers are exactly what the API returns; summary text, titles and
        the answer text are placeholder strings, not model output.

Nothing here reads real messages, so the output is safe to paste into docs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from imrag.captions.images import PreparedImage
from imrag.captions.queue import CaptionQueue
from imrag.cli import synthetic_overrides
from imrag.config import REPO_ROOT, Config, load_config
from imrag.dashboard.api import create_app
from imrag.dashboard.build import build_dashboard
from imrag.db import open_app_db
from imrag.eval.dataset import load_items
from imrag.fixture import build_fixture
from imrag.index import build_index
from imrag.ingest.pipeline import run_ingest
from imrag.llm.fake import FakeGenerator
from imrag.retrieval import RagEngine
from imrag.summarize.prompts import DEFAULT_TOPICS
from imrag.summarize.queue import SummaryQueue

MAX_ITEMS = 2  # lists are cut to this many entries
MAX_TEXT = 160  # long strings are cut to this many characters
ROLES = ("embedding", "answer", "summarizer", "proposer", "judge", "reranker", "reviewer", "captioner")


def trim(value: Any) -> Any:
    if isinstance(value, list):
        return [trim(item) for item in value[:MAX_ITEMS]]
    if isinstance(value, dict):
        return {key: trim(item) for key, item in value.items()}
    if isinstance(value, str) and len(value) > MAX_TEXT:
        return value[:MAX_TEXT] + "..."
    return value


def stand_in_summarizer(prompt: str, system: str | None, schema: dict[str, Any] | None) -> str:
    """Placeholder summaries in the right shape, with topics that vary by input."""
    properties = (schema or {}).get("properties", {})
    pick = int(hashlib.sha1(prompt.encode()).hexdigest()[:6], 16)
    topics = [DEFAULT_TOPICS[pick % 8], DEFAULT_TOPICS[8 + pick % 8]][: 1 + pick % 2]
    if "title" in properties:
        return json.dumps({"title": "Placeholder thread title",
                           "summary": "Placeholder: one or two sentences on what this exchange was about."})
    if "recent" in properties:
        return json.dumps({"summary": "Placeholder: three to five sentences describing the conversation as a whole.",
                           "recent": "Placeholder: what the most recent months were about.", "topics": topics})
    return json.dumps({
        "summary": "Placeholder: two to four sentences on what was discussed this month.",
        "highlights": ["Placeholder: a specific plan, decision or fact, with its date."],
        "topics": topics,
        "tone": ("warm", "playful", "practical")[pick % 3],
    })


def stand_in_answerer(prompt: str, system: str | None, schema: dict[str, Any] | None) -> str:
    """Answers the one example question by finding the gate code in the excerpts it was given."""
    match = re.search(r"^\[(\d+)\] [^\n]*gate code is (\d{4})", prompt, flags=re.MULTILINE)
    if match is None:
        return json.dumps({"found": False, "answer": "", "citations": []})
    return json.dumps({"found": True, "answer": f"The gate code is {match.group(2)}.",
                       "citations": [int(match.group(1))]})


def stand_in_captioner(truth: dict[str, dict[str, str]]) -> Any:
    """Readings for the synthetic media: a photo's known description and text (by its hash),
    a placeholder for anything else, and a placeholder transcript for voice messages."""

    def read(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
        if "description" not in (schema or {}).get("properties", {}):
            return json.dumps({"text": "Placeholder: what was said in this voice message."})
        known = truth.get(hashlib.sha256(images[0]).hexdigest(), {})
        return json.dumps({"description": known.get("description", "Placeholder: what the picture shows."),
                           "text": known.get("text", "")})

    return read


def stand_in_dataset(root: Path, *, summaries: bool = True) -> Config:
    """Build the synthetic dataset under `root` with scripted models and return its config.

    `summaries=False` skips the summarization queue, so the summary-driven views
    are empty (the state before the summarizer has run). Photos, video frames and
    voice messages get stand-in readings (the Photos gallery).
    """
    source = root / "source"
    build_fixture(source)
    cfg = load_config(REPO_ROOT, {
        "paths": {"data_dir": str(root / "data"), "chat_db": str(source / "chat.db"),
                  "addressbook_dir": str(source / "AddressBook"),
                  "contacts_override": str(source / "contacts.local.json"),
                  "attachments_home": str(source / "home")},
        "models": {role: {"backend": "fake", "name": "stand-in"} for role in ROLES},
        "chunking": {"timezone": "UTC"},
    }, use_local=False)
    run_ingest(cfg)
    conn = open_app_db(cfg.paths.app_db)
    try:
        truth = json.loads((source / "photo_truth.json").read_text())
        raw = lambda path: [path.read_bytes()]  # noqa: E731  (the fixture's videos and voice files are placeholders)
        CaptionQueue(cfg, conn, FakeGenerator(cfg.model("captioner"), image_responder=stand_in_captioner(truth)),
                     video_preparer=lambda path, max_px: PreparedImage(path.read_bytes(), converted=False),
                     audio_preparer=raw).run()
    finally:
        conn.close()
    build_index(cfg)
    if summaries:
        conn = open_app_db(cfg.paths.app_db)
        try:
            SummaryQueue(cfg, conn, FakeGenerator(cfg.model("summarizer"), stand_in_summarizer)).run()
        finally:
            conn.close()
    build_dashboard(cfg)
    return cfg


def stand_in_engine(cfg: Config) -> RagEngine:
    """The search/answer engine with the scripted answerer (pass as `engine_factory`)."""
    return RagEngine.open(cfg, answerer=FakeGenerator(cfg.model("answer"), stand_in_answerer))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--stand-in", action="store_true", help="use scripted stand-ins instead of real models")
    args = parser.parse_args()

    temp: Path | None = None
    if args.stand_in:
        temp = Path(tempfile.mkdtemp(prefix="imrag-examples-"))
        cfg = stand_in_dataset(temp)
        client = TestClient(create_app(cfg, engine_factory=stand_in_engine))
        questions = load_items(temp / "source" / "eval_synthetic.jsonl")
    else:
        cfg = load_config()
        cfg = cfg.with_overrides(synthetic_overrides(cfg))
        client = TestClient(create_app(cfg))
        questions = load_items(cfg.paths.chat_db.parent / "eval_synthetic.jsonl")
    question = next(item.question for item in questions if item.qid.startswith("syn-gate_code-"))

    top = client.get("/api/conversations", params={"limit": 1}).json()[0]["conv_id"]
    calls: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/health", None),
        ("GET", "/api/overview", {"top": 2}),
        ("GET", "/api/activity", {"granularity": "month", "start": "2024-01-01", "end": "2024-02-29"}),
        ("GET", "/api/hours", {"conv_id": top}),
        ("GET", "/api/response-times", {"limit": 2}),
        ("GET", "/api/conversations", {"sort": "recent", "limit": 1}),
        ("GET", f"/api/conversations/{top}", None),
        ("GET", "/api/summaries", {"conv_id": top, "limit": 1}),
        ("GET", "/api/topics", {"granularity": "year"}),
        ("GET", "/api/threads/recent", {"limit": 2}),
        ("GET", "/api/search", {"q": question, "k": 1}),
        ("POST", "/api/ask", {"question": question}),
        ("GET", "/api/explore/timelines", {"limit": 1}),
        ("GET", "/api/explore/who-starts", {"limit": 1}),
        ("GET", "/api/explore/reply-speed", {"limit": 1}),
        ("GET", "/api/explore/closest", {"top": 2}),
        ("GET", "/api/explore/reactions", {"people": 1, "messages": 1}),
        ("GET", "/api/explore/words", {"top": 3, "people": 1}),
        ("GET", "/api/explore/on-this-day", {"day": "2025-06-10", "years_ago": 1, "windows": 1}),
    ]
    try:
        for method, path, params in calls:
            if method == "GET":
                response = client.get(path, params=params)
                query = "?" + "&".join(f"{key}={value}" for key, value in params.items()) if params else ""
                print(f"### `GET {path}{query}`\n")
            else:
                response = client.post(path, json=params)
                print(f"### `POST {path}`\n\nBody: `{json.dumps(params)}`\n")
            print("```json")
            print(json.dumps(trim(response.json()), indent=2, ensure_ascii=False))
            print("```\n")
    finally:
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main()
