"""Explore, Word trends (synthetic data only)."""

from __future__ import annotations

import re

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from imrag.config import Config
from imrag.dashboard.word_trends import like_pattern, matcher, split_terms


def test_split_terms() -> None:
    assert split_terms(" LOL, haha ,lol,  see   you ") == ["lol", "haha", "see you"]
    assert split_terms("don’t") == ["don't"]
    for bad in ("", " , ", "a,b,c,d,e", "x" * 41):
        with pytest.raises(HTTPException):
            split_terms(bad)


def test_matcher_matches_whole_words_only() -> None:
    art = matcher("art")
    assert art.search("Art class today") and art.search("the art.")
    assert not art.search("party") and not art.search("artist")
    phrase = matcher("see you")
    assert phrase.search("ok see   you soon") and not phrase.search("seeyou")
    assert matcher("\U0001f602").search("lol\U0001f602\U0001f602")  # emoji match anywhere
    assert matcher("don't").search("I don't know")


def test_like_pattern() -> None:
    assert like_pattern("don't") == "%don%"  # the apostrophe may be curly in the message
    assert like_pattern("see you later") == "%later%"
    assert like_pattern("100%_x") == "%100\\%\\_x%"


def test_word_trend(client: TestClient, dash_cfg: Config) -> None:
    from imrag.db import open_app_db

    conn = open_app_db(dash_cfg.paths.app_db)
    rows = conn.execute("SELECT ts, conv_id, is_from_me, text FROM messages WHERE kind IN ('text', 'attachment') "
                        "AND text IS NOT NULL").fetchall()
    conn.close()
    # The fixture's most common longish word, so the test does not depend on its wording.
    counts: dict[str, int] = {}
    for _, _, _, text in rows:
        for word in set(re.findall(r"[a-z]{5,}", text.lower())):
            counts[word] = counts.get(word, 0) + 1
    word = max(counts, key=lambda w: (counts[w], w))
    expected = [r for r in rows if re.search(rf"(?<!\w){word}(?!\w)", r[3], re.I)]

    data = client.get("/api/explore/word-trend", params={"q": f"{word}, zzqqxx"}).json()
    assert len(data["periods"]) == len(data["messages"]) and data["periods"] == sorted(data["periods"])
    hit, none = data["terms"]
    assert hit["term"] == word and hit["total"] == len(expected) and sum(hit["months"]) == len(expected)
    assert hit["mine"] == sum(r[2] for r in expected)
    assert hit["first"]["ts"] == min(r[0] for r in expected)
    uses = [p["uses"] for p in hit["people"]]
    assert uses == sorted(uses, reverse=True) and all(0 <= p["mine"] <= p["uses"] for p in hit["people"])
    assert none == {"term": "zzqqxx", "total": 0, "mine": 0, "months": [0] * len(data["periods"]),
                    "people": [], "first": None}
    assert client.get("/api/explore/word-trend", params={"q": ""}).status_code == 422
    suggestions = client.get("/api/explore/word-trend/suggestions").json()
    assert all(set(s) == {"token", "year"} for s in suggestions)
