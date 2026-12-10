"""The Explore screens' data: timelines, rhythms, moments and the map (synthetic data only)."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from imrag.config import Config
from imrag.dashboard.api import create_app
from imrag.dashboard.build import build_dashboard
from imrag.dashboard.explore import (
    day_bounds,
    month_index,
    nearest_elsewhere,
    pick_peaks,
    rank_years,
    years_before,
)
from imrag.dashboard.explore_build import YearOf, count_starts, reply_gaps
from imrag.dashboard.words import distinctive, tokenize
from tests.test_dashboard import scalar


# --- 1. relationship timelines ------------------------------------------------------
def test_pick_peaks_keeps_peaks_apart() -> None:
    months = [("2024-01", 5), ("2024-02", 50), ("2024-03", 48), ("2024-04", 47), ("2024-09", 30), ("2025-01", 30)]
    assert pick_peaks(months, 3) == [("2024-02", 50), ("2024-09", 30), ("2025-01", 30)]
    assert pick_peaks(months, 3, min_gap=1) == [("2024-02", 50), ("2024-03", 48), ("2024-04", 47)]
    assert pick_peaks(months, 0) == [] and pick_peaks([], 3) == []
    assert month_index("2025-01") - month_index("2024-12") == 1


def test_timelines(client: TestClient) -> None:
    rows = client.get("/api/explore/timelines", params={"limit": 5}).json()
    cards = client.get("/api/conversations", params={"limit": 5}).json()
    assert [r["conv_id"] for r in rows] == [c["conv_id"] for c in cards]  # busiest first
    for row, card in zip(rows, cards, strict=True):
        assert sum(m["messages"] for m in row["months"]) == row["messages"] == card["messages"]
        periods = [m["period"] for m in row["months"]]
        assert periods == sorted(periods)
        assert 1 <= len(row["peaks"]) <= 3
        busiest = max(m["messages"] for m in row["months"])
        assert row["peaks"][0]["messages"] == busiest
    # The fake summarizer covered every eligible month, so the busiest peaks have summaries.
    assert any(p["summary"] for r in rows for p in r["peaks"])

    groups = client.get("/api/explore/timelines", params={"kind": "group"}).json()
    assert len(groups) == 4 and all(r["kind"] == "group" for r in groups)
    one = client.get("/api/explore/timelines", params={"conv_id": [rows[1]["conv_id"]], "peaks": 5}).json()
    assert [r["conv_id"] for r in one] == [rows[1]["conv_id"]] and len(one[0]["peaks"]) <= 5


def test_timelines_before_any_summaries(indexed_cfg: Config) -> None:
    client = TestClient(create_app(indexed_cfg))
    assert client.get("/api/explore/timelines").status_code == 503  # tables not built
    build_dashboard(indexed_cfg)
    rows = client.get("/api/explore/timelines").json()
    peaks = [p for r in rows for p in r["peaks"]]
    assert peaks and all(p["summary"] is None and p["topics"] == [] and p["tone"] is None for p in peaks)


# --- 2. who starts, double texts ----------------------------------------------------
def test_count_starts() -> None:
    hour, minute = 3600, 60
    t0 = 1_700_000_000  # 2023-11-14 UTC
    rows = [
        (t0, 1),                          # first ever message: my start
        (t0 + 5 * minute, 0),             # a reply
        (t0 + 10 * minute, 0),            # them again 5 min later: a burst, not a double text
        (t0 + 50 * minute, 0),            # them again 40 min later, no reply: their double text
        (t0 + 60 * minute, 1),
        (t0 + 60 * minute + 7 * hour, 0),  # 7 hours of silence: their start
        (t0 + 60 * minute + 9 * hour, 0),  # 2 hours later, still no reply: their double text
        (t0 + 60 * 86400, 1),             # two months later (2024): my start
    ]
    assert count_starts(rows, YearOf(ZoneInfo("UTC"))) == {"2023": [1, 1, 0, 2], "2024": [1, 0, 0, 0]}
    assert count_starts([], YearOf(ZoneInfo("UTC"))) == {}


def test_who_starts(client: TestClient, dash_cfg: Config) -> None:
    data = client.get("/api/explore/who-starts", params={"min_starts": 0, "limit": 500}).json()
    direct = client.get("/api/conversations", params={"kind": "direct", "limit": 500}).json()
    assert {p["conv_id"] for p in data["people"]} == {c["conv_id"] for c in direct}  # one-on-one only
    keys = ("my_starts", "their_starts", "my_double_texts", "their_double_texts")
    for key in keys:  # the yearly totals and the people add up to the same thing
        assert sum(y[key] for y in data["overall"]) == sum(p[key] for p in data["people"])
    for person in data["people"]:
        assert all(sum(y[key] for y in person["years"]) == person[key] for key in keys)
        # every conversation starts somewhere, and nobody starts more conversations than they sent messages
        assert 1 <= person["my_starts"] + person["their_starts"] <= person["messages"]
    totals = [p["my_starts"] + p["their_starts"] for p in data["people"]]
    assert totals == sorted(totals, reverse=True)
    assert [y["year"] for y in data["overall"]] == sorted(y["year"] for y in data["overall"])
    stats = build_dashboard(dash_cfg)
    assert stats["explore"]["who_starts"]["my_starts"] == sum(y["my_starts"] for y in data["overall"])
    assert set(stats["seconds_by_part"]) >= {"activity", "summaries", "who_starts"}

    fewer = client.get("/api/explore/who-starts", params={"min_starts": 100}).json()["people"]
    assert all(p["my_starts"] + p["their_starts"] >= 100 for p in fewer) and len(fewer) < len(data["people"])


# --- 3. reply speed by year ---------------------------------------------------------
def test_reply_gaps() -> None:
    t0 = 1_703_980_800  # 2023-12-31 00:00 UTC
    rows = [(t0, 0), (t0 + 60, 1), (t0 + 90, 1), (t0 + 200, 0), (t0 + 86_400 + 500, 1), (t0 + 86_400 + 600, 0)]
    # me after 60 s; them after 110 s; my next answer is 24h+ later (not a reply); them after 100 s (2024).
    assert reply_gaps(rows, YearOf(ZoneInfo("UTC"))) == {"2023": ([60], [110]), "2024": ([], [100])}


def test_reply_speed(client: TestClient, dash_cfg: Config) -> None:
    data = client.get("/api/explore/reply-speed", params={"min_replies": 5, "limit": 500}).json()
    assert data["overall"] and data["people"]
    assert [y["year"] for y in data["overall"]] == sorted(y["year"] for y in data["overall"])
    for side in ("my", "their"):
        # Yearly reply counts add up to the all-time ones the conversation page uses.
        everyone = client.get("/api/response-times", params={"min_replies": 0, "limit": 500}).json()
        assert sum(y[f"{side}_replies"] for y in data["overall"]) == sum(r[f"{side}_replies"] for r in everyone)
        for y in data["overall"]:
            assert y[f"{side}_median_s"] <= y[f"{side}_p90_s"] <= 86_400
    person = data["people"][0]
    one = client.get("/api/response-times", params={"conv_id": person["conv_id"]}).json()[0]
    assert sum(y["my_replies"] for y in person["years"]) == one["my_replies"]
    assert {p["conv_id"] for p in data["people"]} <= {
        c["conv_id"] for c in client.get("/api/conversations", params={"kind": "direct", "limit": 500}).json()}
    assert build_dashboard(dash_cfg)["explore"]["reply_years"]["years"] == len(data["overall"])


# --- 4. closest people by year ------------------------------------------------------
def test_rank_years() -> None:
    ranks = rank_years([("2024", 7, 10), ("2023", 7, 5), ("2023", 3, 9), ("2024", 3, 10), ("2024", 9, 1)])
    assert list(ranks) == ["2023", "2024"]
    assert ranks["2023"] == {3: (1, 9), 7: (2, 5)}
    assert ranks["2024"] == {3: (1, 10), 7: (2, 10), 9: (3, 1)}  # a tie goes to the lower conv_id


def test_closest(client: TestClient) -> None:
    years = client.get("/api/explore/closest", params={"top": 3}).json()
    direct = {c["conv_id"] for c in client.get("/api/conversations", params={"kind": "direct", "limit": 500}).json()}
    assert [y["year"] for y in years] == sorted(y["year"] for y in years) and len(years) >= 2
    first, second = years[0], years[1]
    assert all(p["last_rank"] is None for p in first["top"]) and first["rose"] == [] and first["faded"] == []
    for y in years:
        assert [p["rank"] for p in y["top"]] == [1, 2, 3]
        assert [p["messages"] for p in y["top"]] == sorted((p["messages"] for p in y["top"]), reverse=True)
        assert {p["conv_id"] for p in y["top"]} <= direct  # one-on-one by default
        assert set(y["rose"]) <= {p["conv_id"] for p in y["top"]}
    # Whoever left last year's top 3 is listed as faded, with this year's (lower) rank.
    last_top = {p["conv_id"] for p in first["top"]}
    assert {p["conv_id"] for p in second["faded"]} == last_top - {p["conv_id"] for p in second["top"]}
    assert all(p["rank"] is None or p["rank"] > 3 for p in second["faded"])

    # The yearly totals match the activity endpoint.
    monthly = client.get("/api/activity", params={"granularity": "month"}).json()
    everyone = client.get("/api/explore/closest", params={"kind": "all"}).json()
    assert any(p["conv_id"] not in direct for y in everyone for p in y["top"])  # a group chat makes the top
    for y in everyone:
        assert y["messages"] == sum(p["sent"] + p["received"] for p in monthly if p["period"].startswith(y["year"]))


# --- 5. reactions -------------------------------------------------------------------
def test_reactions(client: TestClient, dash_cfg: Config) -> None:
    data = client.get("/api/explore/reactions", params={"people": 500, "messages": 200}).json()
    on_mine = scalar(dash_cfg, "SELECT COUNT(*) FROM current_reactions r JOIN messages m ON m.guid = r.target_guid "
                               "WHERE r.is_from_me = 0 AND m.is_from_me = 1")
    assert data["reactions_received"] == on_mine > 0
    assert sum(data["labels"].values()) == sum(p["reactions"] for p in data["people"]) == on_mine
    assert list(data["labels"].values()) == sorted(data["labels"].values(), reverse=True)
    assert data["reactions_given"] == scalar(dash_cfg, "SELECT COUNT(*) FROM current_reactions WHERE is_from_me = 1")
    assert 0 < data["my_messages_reacted"] <= data["my_messages"]

    counts = [p["reactions"] for p in data["people"]]
    assert counts == sorted(counts, reverse=True)
    for person in data["people"]:
        assert sum(person["labels"].values()) == person["reactions"] <= person["my_messages"]
    assert any(p["conv_id"] for p in data["people"])

    top = data["top_messages"]
    assert len(top) == data["my_messages_reacted"]  # the fixture has fewer than 200 reacted messages
    assert [m["reactions"] for m in top] == sorted((m["reactions"] for m in top), reverse=True)
    for message in top:
        assert sum(message["labels"].values()) == message["reactions"] and message["conversation"]
        assert scalar(dash_cfg, f"SELECT is_from_me FROM messages WHERE msg_id = {message['msg_id']}") == 1
    assert any(m["text"] for m in top)
    few = client.get("/api/explore/reactions", params={"people": 2, "messages": 0}).json()
    assert len(few["people"]) == 2 and few["top_messages"] == []


# --- 6. words and emoji -------------------------------------------------------------
def test_tokenize() -> None:
    words, emoji = tokenize("Don\u2019t miss https://example.com/x OK?? 2024 a \U0001F44D\U0001F3FD\U0001F44D \u2764 \u2764\uFE0F")
    assert words == ["don't", "miss", "ok"]  # links, numbers and one-letter words are skipped
    assert emoji == ["\U0001F44D", "\U0001F44D", "\u2764\uFE0F", "\u2764\uFE0F"]  # skin tone and variants merged
    family = "\U0001F468\u200D\U0001F469\u200D\U0001F467"
    assert tokenize(f"us {family} \U0001F1FA\U0001F1F8")[1] == [family, "\U0001F1FA\U0001F1F8"]  # one emoji each


def test_distinctive() -> None:
    target = Counter({"pizza": 40, "the": 100, "rare": 2, "hello": 10})
    rest = Counter({"pizza": 2, "the": 1000, "hello": 100, "other": 418})  # 10x the target's size
    scored = {s.token: s for s in distinctive(target, target + rest)}
    assert "rare" not in scored  # below min_count
    assert next(iter(scored)) == "pizza" and scored["pizza"].z > 5 and scored["pizza"].n == 40
    assert abs(scored["the"].z) < 1 and abs(scored["hello"].z) < 1  # same rate in both: not distinctive


def test_year_of() -> None:
    tz = ZoneInfo("America/New_York")
    year_of = YearOf(tz)
    new_year = int(datetime(2024, 1, 1, tzinfo=tz).timestamp())
    assert year_of(new_year - 1) == "2023" and year_of(new_year) == "2024"


def test_words(client: TestClient, dash_cfg: Config) -> None:
    data = client.get("/api/explore/words", params={"top": 5, "people": 500}).json()
    my_texts = [row[0] for row in _rows(dash_cfg, "SELECT text FROM messages WHERE kind = 'text' AND is_from_me = 1 "
                                                  "AND text IS NOT NULL")]
    me = data["me"]
    assert me["messages"] == len(my_texts)
    assert me["words"] == sum(len(tokenize(t)[0]) for t in my_texts) > 0
    assert me["emoji"] == sum(len(tokenize(t)[1]) for t in my_texts)
    assert [y["key"] for y in data["years"]] == sorted(y["key"] for y in data["years"])
    assert sum(y["messages"] for y in data["years"]) <= me["messages"]
    messages = [p["messages"] for p in data["people"]]
    assert messages == sorted(messages, reverse=True)
    for scope in [me, *data["years"], *data["people"]]:
        assert scope["words"] >= 500 or scope is me
        for kind in ("distinctive_words", "distinctive_emoji"):
            zs = [t["z"] for t in scope[kind]]
            assert zs == sorted(zs, reverse=True) and all(z >= 1.96 for z in zs) and len(zs) <= 5
        counts = [t["n"] for t in scope["top_emoji"]]
        assert counts == sorted(counts, reverse=True)
    assert any(scope["distinctive_words"] for scope in [me, *data["years"], *data["people"]])
    for person in data["people"]:
        assert scalar(dash_cfg, f"SELECT kind FROM conversations WHERE conv_id = {person['conv_id']}") == "direct"


def _rows(cfg: Config, sql: str) -> list[tuple]:
    from imrag.db import open_app_db

    conn = open_app_db(cfg.paths.app_db)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


# --- 7. on this day -----------------------------------------------------------------
def test_years_before_and_day_bounds() -> None:
    assert years_before(date(2024, 2, 29), 1) == date(2023, 2, 28)
    assert years_before(date(2024, 2, 29), 4) == date(2020, 2, 29)
    tz = ZoneInfo("America/New_York")
    start, end = day_bounds("2024-03-10", tz)  # clocks spring forward that night
    assert end - start == 23 * 3600 and datetime.fromtimestamp(start, tz).hour == 0


def busiest_day(cfg: Config) -> tuple[str, int]:
    return _rows(cfg, "SELECT day, SUM(sent + received) FROM dash_daily GROUP BY day ORDER BY 2 DESC, day LIMIT 1")[0]


def test_day(client: TestClient, dash_cfg: Config) -> None:
    day, messages = busiest_day(dash_cfg)
    detail = client.get("/api/explore/day", params={"day": day, "windows": 3}).json()
    assert detail["day"] == day and detail["messages"] == messages == detail["sent"] + detail["received"]
    people = [p["messages"] for p in detail["people"]]
    assert people == sorted(people, reverse=True) and sum(people) <= messages
    start, end = day_bounds(day, ZoneInfo("UTC"))
    assert 0 < len(detail["windows"]) <= 3
    for window in detail["windows"]:
        assert window["start_ts"] < end and window["end_ts"] >= start and window["text"]
    for thread in detail["threads"]:
        assert thread["start_ts"] < end and thread["end_ts"] >= start
    assert all(m["period"] == day[:7] for m in detail["months"])
    assert client.get("/api/explore/day", params={"day": day, "windows": 0}).json()["windows"] == []
    assert client.get("/api/explore/day", params={"day": "2024-3-1"}).status_code == 422


def test_on_this_day(client: TestClient, dash_cfg: Config) -> None:
    day, messages = busiest_day(dash_cfg)
    later = date.fromisoformat(day).replace(year=int(day[:4]) + 2).isoformat()
    data = client.get("/api/explore/on-this-day", params={"day": later}).json()
    assert data["day"] == later and data["first_day"] == _rows(dash_cfg, "SELECT MIN(day) FROM dash_daily")[0][0]
    assert [m["years_ago"] for m in data["moments"]] == [1, 2, 5]
    two = data["moments"][1]
    assert two["day"] == day and two["messages"] == messages and two["windows"]
    assert data["moments"][2]["messages"] == 0 and data["moments"][2]["people"] == []  # before the data starts
    picked = client.get("/api/explore/on-this-day", params={"day": later, "years_ago": [3, 2, 2, 99]}).json()
    assert [m["years_ago"] for m in picked["moments"]] == [2, 3]  # sorted, deduplicated, out of range dropped
    today = client.get("/api/explore/on-this-day").json()
    assert len(today["moments"]) == 3 and today["day"] == datetime.now(ZoneInfo("UTC")).date().isoformat()


def test_on_this_day_without_an_index(dash_cfg: Config) -> None:
    def no_index(cfg: Config) -> Any:
        raise FileNotFoundError("index not built")

    client = TestClient(create_app(dash_cfg, engine_factory=no_index))
    day, messages = busiest_day(dash_cfg)
    detail = client.get("/api/explore/day", params={"day": day}).json()
    assert detail["messages"] == messages and detail["windows"] == []


# --- 8. biggest days ----------------------------------------------------------------
def test_biggest_days(client: TestClient, dash_cfg: Config) -> None:
    days = client.get("/api/explore/biggest-days", params={"limit": 5}).json()
    expected = _rows(dash_cfg, "SELECT day, SUM(sent + received) AS n FROM dash_daily GROUP BY day "
                               "ORDER BY n DESC, day LIMIT 5")
    assert [(d["day"], d["ranked_messages"]) for d in days] == expected
    assert [d["rank"] for d in days] == [1, 2, 3, 4, 5]
    for d in days:
        assert d["messages"] == d["ranked_messages"] and d["windows"] == []

    conv_id = client.get("/api/conversations", params={"limit": 1}).json()[0]["conv_id"]
    mine = client.get("/api/explore/biggest-days", params={"limit": 3, "conv_id": conv_id}).json()
    for d in mine:
        assert d["ranked_messages"] <= d["messages"]
        assert any(p["conv_id"] == conv_id and p["messages"] == d["ranked_messages"] for p in d["people"])
    assert client.get("/api/explore/biggest-days", params={"conv_id": 999999}).json() == []


# --- 9. surprise me -----------------------------------------------------------------
def test_window(client: TestClient, dash_cfg: Config) -> None:
    from imrag.index import open_index

    store = open_index(dash_cfg)
    chunk = store.get_chunks([store.chunk_ids_with(1)[0]])
    chunk_id, row = next(iter(chunk.items()))
    store.close()
    win = client.get("/api/explore/window", params={"chunk_id": chunk_id}).json()
    assert (win["conv_id"], win["start_ts"], win["messages"], win["text"]) == (
        row.conv_id, row.start_ts, row.n_messages, row.text)
    if win["month"] is not None:
        assert win["month"]["conv_id"] == row.conv_id
        assert win["month"]["period"] == datetime.fromtimestamp(row.start_ts, ZoneInfo("UTC")).strftime("%Y-%m")
    assert client.get("/api/explore/window", params={"chunk_id": 10**9}).status_code == 404


def test_surprise(client: TestClient, dash_cfg: Config) -> None:
    from imrag.index import open_index

    store = open_index(dash_cfg)
    default_size = max(2, store.size_quantile(0.75))
    big = set(store.chunk_ids_with(default_size))
    store.close()
    first = client.get("/api/explore/surprise", params={"seed": 7}).json()
    assert first["min_messages"] == default_size and first["pool"] == len(big)
    assert first["chunk_id"] in big and first["messages"] >= default_size
    assert client.get("/api/explore/surprise", params={"seed": 7}).json()["chunk_id"] == first["chunk_id"]
    seen = {client.get("/api/explore/surprise", params={"seed": s}).json()["chunk_id"] for s in range(8)}
    assert len(seen) > 1  # it really is random
    assert client.get("/api/explore/surprise", params={"min_messages": 1}).json()["pool"] >= len(big)
    assert client.get("/api/explore/surprise", params={"min_messages": 10**6}).status_code == 404


def test_surprise_without_an_index(dash_cfg: Config) -> None:
    def no_index(cfg: Config) -> Any:
        raise FileNotFoundError("index not built")

    client = TestClient(create_app(dash_cfg, engine_factory=no_index))
    response = client.get("/api/explore/surprise")
    assert response.status_code == 503 and "index" in response.json()["detail"].lower()


# --- 10. similar moments ------------------------------------------------------------
def test_nearest_elsewhere() -> None:
    import numpy as np

    day = 86400
    vectors = np.array([[1, 0], [0.99, 0.14], [0.98, 0.2], [0.9, 0.44], [0, 1], [0.97, 0.24]], dtype=np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    embedded = (
        np.array([10, 11, 12, 13, 14, 15]),  # chunk ids, in order
        np.array([1, 1, 2, 2, 3, 2]),  # conversations
        np.array([0, 5 * day, 100 * day, 300 * day, 400 * day, 101 * day]),  # start times
        np.zeros(6), vectors,
    )

    def month_of(ts: int) -> str:
        return str(ts // (30 * day))

    near = nearest_elsewhere(embedded, 10, k=5, min_gap_s=60 * day, month_of=month_of)
    # 11 is too close in time; 15 shares a conversation-month with the better 12; 14 means something else.
    assert [c for c, _ in near] == [12, 13, 14]
    assert near[0][1] > near[1][1] > near[2][1]
    assert [c for c, _ in nearest_elsewhere(embedded, 10, 5, 0, month_of, "same")] == [11]
    assert 11 not in [c for c, _ in nearest_elsewhere(embedded, 10, 5, 0, month_of, "other")]
    assert nearest_elsewhere(embedded, 10, 1, 0, month_of)[0][0] == 11  # no gap: the neighbour wins
    try:
        nearest_elsewhere(embedded, 99, 5, 0, month_of)
        raise AssertionError("expected KeyError")
    except KeyError:
        pass


def test_similar(client: TestClient) -> None:
    source = client.get("/api/explore/surprise", params={"seed": 1}).json()
    data = client.get("/api/explore/similar", params={"chunk_id": source["chunk_id"], "k": 6}).json()
    assert data["source"]["chunk_id"] == source["chunk_id"]
    matches = data["matches"]
    assert 0 < len(matches) <= 6
    assert [m["score"] for m in matches] == sorted((m["score"] for m in matches), reverse=True)
    months = [(m["conv_id"], datetime.fromtimestamp(m["start_ts"], ZoneInfo("UTC")).strftime("%Y-%m")) for m in matches]
    assert len(set(months)) == len(months)
    for m in matches:
        assert abs(m["start_ts"] - source["start_ts"]) >= 60 * 86400 and m["text"] and -1 <= m["score"] <= 1
    same = client.get("/api/explore/similar", params={"chunk_id": source["chunk_id"], "conversation": "same",
                                                      "min_gap_days": 0}).json()["matches"]
    assert all(m["conv_id"] == source["conv_id"] for m in same)
    assert client.get("/api/explore/similar", params={"chunk_id": 10**9}).status_code == 404


# --- 11. the map --------------------------------------------------------------------
def test_pca_2d() -> None:
    import numpy as np

    from imrag.dashboard.explore_build import pca_2d, to_unit_square

    rng = np.random.default_rng(0)
    along = rng.normal(size=200)
    across = rng.normal(size=200) * 0.1
    # Points spread mostly along (1, 1, 0) and a little along (1, -1, 0), in 3 dimensions.
    points = np.outer(along, [1, 1, 0]) + np.outer(across, [1, -1, 0]) + 5
    coords, explained = pca_2d(points)
    assert coords.shape == (200, 2)
    assert explained[0] > 0.95 and explained[0] + explained[1] > 0.999
    assert abs(np.corrcoef(coords[:, 0], along)[0, 1]) > 0.999  # x follows the main direction
    again, _ = pca_2d(points)
    assert np.allclose(coords, again)  # same orientation every time
    scaled = to_unit_square(np.append(np.arange(100.0), 1e6))  # one huge outlier
    assert scaled.min() == 0 and scaled.max() == 1 and scaled[50] > 0.4  # the rest is not squashed


def test_map(client: TestClient, dash_cfg: Config) -> None:
    from imrag.index import open_index

    store = open_index(dash_cfg)
    embedded_ids = [int(c) for c in store.embedded()[0]]
    store.close()
    data = client.get("/api/explore/map").json()
    assert data["chunk_id"] == embedded_ids  # every window with a vector, in id order
    n = len(embedded_ids)
    assert all(len(data[key]) == n for key in ("conv_id", "ts", "messages", "x", "y"))
    assert all(0 <= v <= 1 for v in data["x"] + data["y"])
    assert sum(c["points"] for c in data["conversations"]) == n
    assert data["method"] == "tsne" and data["explained"] == []  # explained is for PCA only
    win = client.get("/api/explore/window", params={"chunk_id": data["chunk_id"][0]}).json()
    assert win["conv_id"] == data["conv_id"][0] and win["start_ts"] == data["ts"][0]


def test_to_unit_box_keeps_the_shape() -> None:
    import numpy as np

    from imrag.dashboard.explore_build import to_unit_box

    rng = np.random.default_rng(0)
    wide = np.column_stack([rng.uniform(0, 10, 500), rng.uniform(0, 1, 500)])  # 10 times wider than tall
    boxed = to_unit_box(np.vstack([wide, [[1e6, 0]]]))  # plus one stray far away
    assert boxed.min() >= 0 and boxed.max() <= 1
    width = np.ptp(boxed[:500, 0])
    height = np.ptp(boxed[:500, 1])
    assert 0.9 < width <= 1 and 8 < width / height < 12  # same scale on both axes: still wide
    assert boxed[500, 0] == 1  # the stray is clipped to the edge, not squashing the rest


def test_tsne_keeps_neighbours_together() -> None:
    import numpy as np

    from imrag.dashboard.explore_build import find_regions, tsne_2d

    rng = np.random.default_rng(0)
    centres = rng.normal(size=(3, 64)) * 5
    groups = np.repeat([0, 1, 2], [60, 40, 20])
    points = centres[groups] + rng.normal(size=(120, 64))
    coords = tsne_2d(points)
    assert coords.shape == (120, 2)
    assert np.allclose(coords, tsne_2d(points))  # seeded: the same vectors give the same map
    regions = find_regions(coords, 3)
    # The three groups come out as the three regions, numbered biggest first.
    assert [set(regions[groups == g]) for g in (0, 1, 2)] == [{0}, {1}, {2}]


def test_window_words() -> None:
    from imrag.dashboard.explore_build import window_words

    text = ("Chat with Maya Patel — Tuesday, January 10, 2023\n"
            "Maya: the wifi is slow again [2 photos]\n"
            "Me: router reboot time (\u2764\ufe0f Maya)")
    assert window_words(text) == ["the", "wifi", "is", "slow", "again", "router", "reboot", "time"]


def test_person_map(client: TestClient, dash_cfg: Config) -> None:
    from imrag.dashboard.explore_build import FILLER_WORDS, PERSON_MAP_MIN_WINDOWS

    data = client.get("/api/explore/map").json()
    with_map = [c for c in data["conversations"] if c["has_map"]]
    assert with_map, "the fixture should have at least one conversation big enough for its own map"
    assert all(c["points"] >= PERSON_MAP_MIN_WINDOWS for c in with_map)
    assert all(not c["has_map"] for c in data["conversations"] if c["points"] < PERSON_MAP_MIN_WINDOWS)
    conv = with_map[0]
    one = client.get("/api/explore/map/person", params={"conv_id": conv["conv_id"]}).json()
    assert one["title"] == conv["title"] and len(one["chunk_id"]) == conv["points"]
    mine = {c for c, v in zip(data["chunk_id"], data["conv_id"], strict=True) if v == conv["conv_id"]}
    assert set(one["chunk_id"]) == mine
    assert all(len(one[key]) == conv["points"] for key in ("ts", "messages", "x", "y", "region"))
    assert all(0 <= v <= 1 for v in one["x"] + one["y"])
    regions = one["regions"]
    assert [r["region"] for r in regions] == list(range(len(regions))) and len(regions) >= 3
    assert sorted(set(one["region"])) == [r["region"] for r in regions]
    sizes = [r["windows"] for r in regions]
    assert sizes == sorted(sizes, reverse=True) and sum(sizes) == conv["points"]
    assert all(r["from_ts"] <= r["to_ts"] and len(r["words"]) <= 4 for r in regions)
    assert not {w for r in regions for w in r["words"]} & FILLER_WORDS  # never "the", "lol", ...
    small = [c for c in data["conversations"] if not c["has_map"]]
    if small:
        assert client.get("/api/explore/map/person", params={"conv_id": small[0]["conv_id"]}).status_code == 404


def test_map_is_rebuilt_only_when_the_index_changes(dash_cfg: Config) -> None:
    again = build_dashboard(dash_cfg)
    assert again["explore"]["map"]["reused"] is True and again["explore"]["map"]["points"] > 0
    from imrag.db import open_app_db

    conn = open_app_db(dash_cfg.paths.app_db)
    conn.execute("UPDATE dash_map_source SET fingerprint = 'stale'")
    conn.commit()
    conn.close()
    rebuilt = build_dashboard(dash_cfg)
    assert rebuilt["explore"]["map"]["reused"] is False
    assert rebuilt["explore"]["map"]["points"] == again["explore"]["map"]["points"]
    assert rebuilt["explore"]["map"]["person_maps"] == again["explore"]["map"]["person_maps"] > 0


def test_map_without_an_index(cfg: Config) -> None:
    result = build_dashboard(cfg)  # ingested, but never indexed
    assert result["explore"]["map"]["points"] == 0
    client = TestClient(create_app(cfg))
    assert client.get("/api/explore/map").json()["chunk_id"] == []
