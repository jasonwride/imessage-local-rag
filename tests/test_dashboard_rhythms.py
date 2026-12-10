"""Explore, Rhythms: when you text, silences, marathons (synthetic data only)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from imrag.config import Config
from imrag.dashboard.rhythms import find_marathons, night_of


def test_a_night_runs_until_5am() -> None:
    tz = ZoneInfo("America/New_York")
    assert night_of(datetime(2024, 3, 9, 23, 30, tzinfo=tz)) == ("2024-03-09", 18 * 60 + 30)
    assert night_of(datetime(2024, 3, 10, 1, 0, tzinfo=tz)) == ("2024-03-09", 20 * 60)  # 1 am: still Saturday night
    assert night_of(datetime(2024, 3, 10, 5, 0, tzinfo=tz)) == ("2024-03-10", 0)


def test_marathons_end_at_a_20_minute_pause() -> None:
    minute = 60
    rows = [(1, t * minute, t % 2) for t in (0, 5, 10, 15, 19)]  # five messages, never 20 minutes apart
    rows += [(1, 39 * minute, 1), (1, 40 * minute, 0)]  # 20 minutes later: a new run of two
    rows += [(2, 0, 1)]  # a lone message is not a run
    assert find_marathons(rows) == [(1, 0, 19 * minute, 5, 3), (1, 39 * minute, 40 * minute, 2, 1)]


def test_rhythms(client: TestClient, dash_cfg: Config) -> None:
    from imrag.db import open_app_db

    data = client.get("/api/explore/rhythms", params={"limit": 20}).json()
    conn = open_app_db(dash_cfg.paths.app_db)
    mine, theirs = conn.execute(
        "SELECT SUM(is_from_me), SUM(1 - is_from_me) FROM messages WHERE kind IN ('text', 'attachment')").fetchone()
    conn.close()
    years = data["years"]
    assert years and [y["year"] for y in years] == sorted(y["year"] for y in years)
    assert sum(sum(y["sent"]) for y in years) == mine and sum(sum(y["received"]) for y in years) == theirs
    for y in years:
        assert len(y["sent"]) == 24 and 0 <= y["late_share"] + y["early_share"] <= 1
        if y["days"]:
            assert 0 <= y["first_min"] <= y["last_min"] < 24 * 60

    silences = data["silences"]
    assert all(s["days"] >= 30 and s["end_ts"] > s["start_ts"] for s in silences)
    assert [s["end_ts"] - s["start_ts"] for s in silences] == sorted((s["end_ts"] - s["start_ts"] for s in silences), reverse=True)
    assert all(s["kind"] == "direct" for s in silences)
    assert 0 <= data["silences_broken_by_me"] <= data["silence_count"] >= len(silences)

    marathons = data["marathons"]
    assert marathons and [m["messages"] for m in marathons] == sorted((m["messages"] for m in marathons), reverse=True)
    assert all(m["messages"] >= 2 and 0 <= m["mine"] <= m["messages"] and m["end_ts"] >= m["start_ts"] for m in marathons)

    one = marathons[0]["conv_id"]
    theirs_only = client.get("/api/explore/rhythms", params={"conv_id": one}).json()
    assert theirs_only["marathons"] and all(m["conv_id"] == one for m in theirs_only["marathons"])
    assert all(s["conv_id"] == one for s in theirs_only["silences"])
    assert theirs_only["years"] == data["years"]  # the hours are always everyone's
