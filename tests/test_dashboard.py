"""Dashboard data layer: the precomputed tables and the local API contract."""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from imrag.cli import cmd_refresh, cmd_serve
from imrag.config import Config, ConfigError
from imrag.dashboard.api import STATIC_DIR, _db, create_app
from imrag.dashboard.build import build_dashboard, longest_streak, percentile
from imrag.db import open_app_db
from imrag.retrieval import NOT_FOUND_TEXT


def scalar(cfg: Config, sql: str) -> Any:
    conn = open_app_db(cfg.paths.app_db)
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


# --- helpers ------------------------------------------------------------------------
def test_percentile_and_streak() -> None:
    assert percentile([], 0.5) is None
    assert percentile([5], 0.9) == 5
    assert percentile([1, 2, 3, 4, 100], 0.5) == 3
    assert percentile(list(range(1, 101)), 0.9) == 90
    days = {date(2024, 3, d) for d in (1, 2, 3, 7, 8, 20)} | {date(2024, 2, 29)}
    assert longest_streak(days) == 4  # Feb 29 - Mar 3, across the month boundary
    assert longest_streak(set()) == 0


# --- build --------------------------------------------------------------------------
def test_tables_add_up_to_the_messages(dash_cfg: Config) -> None:
    chunkable = "kind IN ('text', 'attachment')"
    total = scalar(dash_cfg, f"SELECT COUNT(*) FROM messages WHERE {chunkable}")
    sent = scalar(dash_cfg, f"SELECT COUNT(*) FROM messages WHERE {chunkable} AND is_from_me = 1")
    assert scalar(dash_cfg, "SELECT SUM(sent + received) FROM dash_daily") == total
    assert scalar(dash_cfg, "SELECT SUM(sent) FROM dash_daily") == sent
    assert scalar(dash_cfg, "SELECT SUM(sent + received) FROM dash_hourly") == total
    assert scalar(dash_cfg, "SELECT SUM(messages) FROM dash_conversations") == total
    assert scalar(dash_cfg, "SELECT COUNT(*) FROM dash_conversations") == 19  # 15 direct + 4 group

    meta = json.loads(scalar(dash_cfg, "SELECT value FROM dash_meta WHERE key = 'totals'"))
    assert (meta["messages"], meta["sent"], meta["conversations"]) == (total, sent, 19)
    assert meta["longest_streak"] >= 1 and meta["active_days"] > 100
    assert json.loads(scalar(dash_cfg, "SELECT value FROM dash_meta WHERE key = 'timezone'")) == "UTC"

    # Reply times exist only for direct conversations and are within the 24h window.
    assert scalar(dash_cfg, "SELECT COUNT(*) FROM dash_response_times r JOIN conversations c USING (conv_id) "
                            "WHERE c.kind = 'group'") == 0
    assert scalar(dash_cfg, "SELECT MAX(my_p90_s) FROM dash_response_times") <= 86_400
    assert scalar(dash_cfg, "SELECT COUNT(*) FROM dash_response_times WHERE period = 'all'") > 5


def test_summary_tables_follow_the_queue(dash_cfg: Config) -> None:
    months = scalar(dash_cfg, "SELECT COUNT(*) FROM summary_jobs WHERE kind = 'month' AND status = 'done'")
    assert scalar(dash_cfg, "SELECT COUNT(*) FROM dash_month_summaries") == months > 0
    assert scalar(dash_cfg, "SELECT COUNT(*) FROM dash_threads") == scalar(
        dash_cfg, "SELECT COUNT(*) FROM summary_jobs WHERE kind = 'thread'") > 0
    assert scalar(dash_cfg, "SELECT COUNT(*) FROM dash_conversations WHERE profile IS NOT NULL") == scalar(
        dash_cfg, "SELECT COUNT(*) FROM summary_jobs WHERE kind = 'contact'")
    # A month's messages are split across its topics, so topic weights add back up.
    assert scalar(dash_cfg, "SELECT ROUND(SUM(messages)) FROM dash_topics") == scalar(
        dash_cfg, "SELECT SUM(messages) FROM dash_month_summaries")
    coverage = json.loads(scalar(dash_cfg, "SELECT value FROM dash_meta WHERE key = 'summaries'"))
    assert coverage["month_summaries"] == coverage["months_eligible"] == months
    assert coverage["model"] == "fake-summarizer" and coverage["prompt_version"] == "v1"


def test_rebuild_replaces_everything(dash_cfg: Config) -> None:
    def snapshot() -> list[Any]:
        conn = open_app_db(dash_cfg.paths.app_db)
        rows = [conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in
                ("dash_daily", "dash_hourly", "dash_response_times", "dash_month_summaries", "dash_topics")]
        conn.close()
        return [[tuple(r) for r in table] for table in rows]

    before = snapshot()
    stats = build_dashboard(dash_cfg)
    assert snapshot() == before
    assert stats["seconds"] < 30 and stats["totals"]["messages"] > 0


def test_builds_without_any_summaries(indexed_cfg: Config) -> None:
    stats = build_dashboard(indexed_cfg)
    assert stats["summaries"] == {"month_summaries": 0, "months_eligible": 0, "profiles": 0, "threads": 0,
                                  "model": None, "prompt_version": None}
    client = TestClient(create_app(indexed_cfg))
    card = client.get("/api/conversations").json()[0]
    assert card["profile"] is None and card["top_topics"] == []
    assert client.get("/api/topics").json() == [] and client.get("/api/threads/recent").json() == []


# --- API ----------------------------------------------------------------------------
def test_health_and_unbuilt_dashboard(indexed_cfg: Config) -> None:
    client = TestClient(create_app(indexed_cfg))
    assert client.get("/api/health").json() == {"status": "ok", "version": "0.1.0", "dashboard_built": False}
    response = client.get("/api/overview")
    assert response.status_code == 503 and "imrag dashboard build" in response.json()["detail"]


def test_overview(client: TestClient) -> None:
    data = client.get("/api/overview", params={"top": 5}).json()
    assert data["timezone"] == "UTC" and data["my_name"] == "Me"
    assert data["totals"]["messages"] == data["totals"]["sent"] + data["totals"]["received"]
    counts = [c["messages"] for c in data["top_conversations"]]
    assert len(counts) == 5 and counts == sorted(counts, reverse=True)
    assert data["top_conversations"][0]["title"] == "Maya Patel"
    assert 0 <= data["busiest_hour"]["dow"] <= 6 and 0 <= data["busiest_hour"]["hour"] <= 23
    assert data["summaries"]["profiles"] > 0


def test_activity_granularities_agree(client: TestClient) -> None:
    total = client.get("/api/overview").json()["totals"]["messages"]
    series = {g: client.get("/api/activity", params={"granularity": g}).json() for g in ("day", "week", "month")}
    for points in series.values():
        assert sum(p["sent"] + p["received"] for p in points) == total
        assert [p["period"] for p in points] == sorted(p["period"] for p in points)
    assert len(series["day"]) > len(series["week"]) > len(series["month"])
    assert all(len(p["period"]) == 7 for p in series["month"])
    assert all(date.fromisoformat(p["period"]).weekday() == 0 for p in series["week"])  # weeks start on Monday

    conv_id = client.get("/api/conversations").json()[0]["conv_id"]
    one = client.get("/api/activity", params={"conv_id": conv_id}).json()
    assert 0 < sum(p["sent"] + p["received"] for p in one) < total
    window = client.get("/api/activity", params={"granularity": "day", "start": "2024-03-01", "end": "2024-03-31"}).json()
    assert window and all("2024-03-01" <= p["period"] <= "2024-03-31" for p in window)
    assert client.get("/api/activity", params={"start": "March"}).status_code == 422


def test_hours_and_response_times(client: TestClient) -> None:
    cells = client.get("/api/hours").json()
    assert sum(c["sent"] + c["received"] for c in cells) == client.get("/api/overview").json()["totals"]["messages"]
    assert len({(c["dow"], c["hour"]) for c in cells}) == len(cells) <= 7 * 24

    overall = client.get("/api/response-times", params={"min_replies": 5}).json()
    assert overall and all(r["period"] == "all" and r["my_replies"] >= 5 for r in overall)
    assert all(r["my_median_s"] <= r["my_p90_s"] for r in overall)
    one = client.get("/api/response-times", params={"conv_id": overall[0]["conv_id"]}).json()
    assert one[0]["period"] == "all" and len(one) > 1
    assert [r["period"] for r in one[1:]] == sorted(r["period"] for r in one[1:])


def test_conversations_list_and_detail(client: TestClient) -> None:
    everyone = client.get("/api/conversations", params={"limit": 500}).json()
    assert len(everyone) == 19
    groups = client.get("/api/conversations", params={"kind": "group"}).json()
    assert len(groups) == 4 and all(c["kind"] == "group" and c["members"] for c in groups)
    matches = [c["title"] for c in client.get("/api/conversations", params={"q": "maya"}).json()]
    assert matches[0] == "Maya Patel" and len(matches) == 2  # her direct chat and the group titled by members
    assert all("maya" in title.lower() for title in matches)
    recent = client.get("/api/conversations", params={"sort": "recent"}).json()
    assert [c["last_ts"] for c in recent] == sorted((c["last_ts"] for c in recent), reverse=True)
    page = client.get("/api/conversations", params={"limit": 3, "offset": 3}).json()
    assert [c["conv_id"] for c in page] == [c["conv_id"] for c in everyone[3:6]]

    card = everyone[0]
    assert card["profile"] == {"summary": "You talk often.", "recent": "Lately, plans.", "topics": ["travel"]}
    assert card["top_topics"][0]["topic"] in ("food", "plans and logistics")
    assert card["sent"] + card["received"] == card["messages"] and card["longest_streak"] >= 1

    detail = client.get(f"/api/conversations/{card['conv_id']}").json()
    assert detail["conversation"] == card
    assert sum(p["sent"] + p["received"] for p in detail["activity"]) == card["messages"]
    assert detail["months"] and all(m["conv_id"] == card["conv_id"] for m in detail["months"])
    assert detail["response_times"][0]["period"] == "all"
    assert client.get("/api/conversations/999999").status_code == 404


def test_summaries_topics_and_threads(client: TestClient) -> None:
    summaries = client.get("/api/summaries", params={"limit": 500}).json()
    assert summaries and [s["period"] for s in summaries] == sorted((s["period"] for s in summaries), reverse=True)
    first = summaries[0]
    assert set(first) == {"conv_id", "title", "period", "messages", "summary", "highlights", "topics", "tone"}
    assert client.get("/api/summaries", params={"period": first["period"], "conv_id": first["conv_id"]}).json() == [first]

    monthly = client.get("/api/topics").json()
    yearly = client.get("/api/topics", params={"granularity": "year"}).json()
    quarterly = client.get("/api/topics", params={"granularity": "quarter"}).json()
    total = sum(s["messages"] for s in summaries)
    for points in (monthly, quarterly, yearly):
        assert sum(p["messages"] for p in points) == pytest.approx(total, abs=len(points) * 0.06)
    assert {p["period"] for p in yearly} <= {"2023", "2024", "2025"}
    assert all("-Q" in p["period"] for p in quarterly)

    threads = client.get("/api/threads/recent", params={"limit": 5}).json()
    assert len(threads) == 5 and [t["end_ts"] for t in threads] == sorted((t["end_ts"] for t in threads), reverse=True)
    assert threads[0]["title"] == "A short exchange" and threads[0]["conversation"]


def test_search_and_ask(client: TestClient) -> None:
    hits = client.get("/api/search", params={"q": "dinner with Maya", "k": 3}).json()
    assert len(hits) == 3 and hits[0]["text"] and hits[0]["conversation"]
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)
    assert client.get("/api/search", params={"q": ""}).status_code == 422

    # The fake answer model returns an empty object, i.e. "found" is false.
    answer = client.post("/api/ask", json={"question": "What is Jordan allergic to?"}).json()
    assert answer == {"status": "not_found", "answer": NOT_FOUND_TEXT, "citations": [],
                      "asked": "What is Jordan allergic to?"}
    assert client.post("/api/ask", json={"question": ""}).status_code == 422


def test_api_is_local_only_and_documented(client: TestClient, dash_cfg: Config) -> None:
    allowed = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    refused = client.get("/api/health", headers={"Origin": "https://example.com"})
    assert "access-control-allow-origin" not in refused.headers

    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {
        "/api/health", "/api/overview", "/api/activity", "/api/hours", "/api/response-times",
        "/api/conversations", "/api/conversations/{conv_id}", "/api/summaries", "/api/topics",
        "/api/threads/recent", "/api/search", "/api/ask",
        "/api/explore/timelines", "/api/explore/who-starts", "/api/explore/reply-speed",
        "/api/explore/closest", "/api/explore/reactions", "/api/explore/words",
        "/api/explore/day", "/api/explore/on-this-day", "/api/explore/biggest-days",
        "/api/explore/window", "/api/explore/surprise", "/api/explore/similar", "/api/explore/map",
        "/api/explore/map/person", "/api/explore/rhythms",
        "/api/explore/word-trend", "/api/explore/word-trend/suggestions",
        "/api/explore/style", "/api/explore/year",
        "/api/media", "/api/media/{att_id}/thumb", "/api/media/{att_id}/file",
    }
    exposed = dash_cfg.with_overrides({"api": {"host": "0.0.0.0"}})
    with pytest.raises(ConfigError, match="only serves this machine"):
        cmd_serve(exposed, argparse.Namespace(port=0))


def test_dashboard_page_is_served_with_a_strict_policy(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "<title>Bubbles" in page.text and 'src="js/app.js"' in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'self'" in policy and "connect-src 'self'" in policy and "script-src 'self'" in policy

    for asset in ("style.css", "favicon.svg", "js/app.js", "js/charts.js", "js/views/overview.js"):
        response = client.get(f"/{asset}")
        assert response.status_code == 200, asset
        assert response.headers["content-security-policy"] == policy
    assert "javascript" in client.get("/js/api.js").headers["content-type"]

    # The API and its docs still win over the static files, and nothing outside static/ is reachable.
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/docs").status_code == 200
    assert client.get("/nope.js").status_code == 404
    assert client.get("/../config.toml").status_code == 404
    assert client.get("/%2e%2e/config.toml").status_code == 404


def test_dashboard_page_loads_nothing_from_elsewhere() -> None:
    """Every asset is local, and message text is never inserted as HTML."""
    files = [p for p in STATIC_DIR.rglob("*") if p.is_file()]
    assert {p.suffix for p in files} <= {".html", ".css", ".js", ".svg"}
    for path in files:
        text = path.read_text(encoding="utf-8")
        urls = set(re.findall(r"(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s\"')]*", text))
        assert urls <= {"http://www.w3.org/2000/svg"}, (path.name, urls)  # the SVG namespace is a name, not a fetch
        assert not re.search(r"@import|\.innerHTML|\.outerHTML|insertAdjacentHTML|\beval\(", text), path.name


def test_db_connection_can_cross_threads(client: TestClient) -> None:
    """FastAPI may open a request's connection on one worker thread and use it on another."""
    request = SimpleNamespace(app=client.app)
    connections = _db(request)  # type: ignore[arg-type]
    conn = next(connections)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(lambda: conn.execute("SELECT COUNT(*) FROM dash_meta").fetchone()[0]).result() > 0
    connections.close()


def test_refresh_runs_the_whole_pipeline(indexed_cfg: Config, capsys: pytest.CaptureFixture[str]) -> None:
    assert cmd_refresh(indexed_cfg, argparse.Namespace(skip_summaries=False)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ingest"].get("messages_inserted", 0) == 0  # nothing new in the source
    assert report["index"]["embedded"] == 0 and report["index"]["chunks"] > 0
    # The fake summarizer returns nothing usable, so jobs fail, but the refresh still completes.
    assert report["summaries"]["stopped"] == "finished"
    assert report["dashboard"]["totals"]["messages"] > 0
    assert TestClient(create_app(indexed_cfg)).get("/api/overview").status_code == 200
