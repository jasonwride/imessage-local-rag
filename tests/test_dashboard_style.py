"""Explore, Style (synthetic data only)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from imrag.config import Config
from imrag.dashboard import style
from imrag.dashboard.style import COUNTERS, message_counts


def test_message_counts() -> None:
    row = dict(zip(COUNTERS, message_counts("  are you coming? https://x.y  ", "image,image,audio", True), strict=True))
    assert row == {"messages": 1, "texts": 1, "chars": len("are you coming? https://x.y"), "turns": 1, "questions": 1,
                   "links": 1, "long_texts": 0, "photos": 2, "videos": 0, "voice": 1}
    photo_only = dict(zip(COUNTERS, message_counts(None, "video", False), strict=True))
    assert photo_only["texts"] == 0 and photo_only["turns"] == 0 and photo_only["videos"] == 1


def test_style(dash_cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    from imrag.dashboard.api import create_app
    from imrag.dashboard.build import build_dashboard
    from imrag.db import open_app_db

    minimum = 20  # the small fixture has no one-on-one conversation of 200 messages
    monkeypatch.setattr(style, "PERSON_MIN_MESSAGES", minimum)
    build_dashboard(dash_cfg)
    client = TestClient(create_app(dash_cfg))
    data = client.get("/api/explore/style").json()
    conn = open_app_db(dash_cfg.paths.app_db)
    mine, theirs = conn.execute(
        "SELECT SUM(is_from_me), SUM(1 - is_from_me) FROM messages WHERE kind IN ('text', 'attachment')").fetchone()
    sizes = dict(conn.execute("SELECT conv_id, messages FROM dash_conversations").fetchall())
    conn.close()
    assert data["years"] and sum(y["me"]["messages"] for y in data["years"]) == mine
    assert sum(y["them"]["messages"] for y in data["years"]) == theirs
    for y in data["years"]:
        for side in (y["me"], y["them"]):
            assert side["per_turn"] >= 1 or side["messages"] == 0
            assert all(0 <= side[k] <= 1 for k in ("question_share", "link_share", "long_share"))
    people = data["people"]
    assert people and all(p["kind"] == "direct" for p in people)
    assert all(p["me"]["messages"] + p["them"]["messages"] >= minimum for p in people)
    assert [sizes[p["conv_id"]] for p in people] == sorted((sizes[p["conv_id"]] for p in people), reverse=True)
    assert len(client.get("/api/explore/style", params={"people": 1}).json()["people"]) == 1
