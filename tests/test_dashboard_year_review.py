"""Explore, Year in review (synthetic data only)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from imrag.config import Config


def test_year_review(client: TestClient, dash_cfg: Config) -> None:
    from imrag.db import open_app_db

    latest = client.get("/api/explore/year").json()
    years = latest["years"]
    assert years == sorted(years) and latest["year"] == years[-1]
    conn = open_app_db(dash_cfg.paths.app_db)
    for year in years:
        data = client.get("/api/explore/year", params={"year": year}).json()
        sent, received = conn.execute("SELECT SUM(sent), SUM(received) FROM dash_daily WHERE substr(day, 1, 4) = ?",
                                      (year,)).fetchone()
        t = data["totals"]
        assert (t["sent"], t["received"], t["messages"]) == (sent, received, sent + received)
        assert sum(m["messages"] for m in data["months"]) == t["messages"]
        assert all(m["period"].startswith(year) for m in data["months"])
        assert (data["previous"] is None) == (year == years[0])
        ranks = [p["rank"] for p in data["people"]]
        assert ranks == list(range(1, len(ranks) + 1)) and len(ranks) <= 5
        counts = [p["messages"] for p in data["people"]]
        assert counts == sorted(counts, reverse=True)
        if data["biggest_day"]:
            assert data["biggest_day"]["day"].startswith(year)
            assert sum(p["messages"] for p in data["biggest_day"]["people"]) <= data["biggest_day"]["messages"]
        if data["marathon"]:
            assert data["marathon"]["messages"] >= 2
        assert all(m["conv_id"] in {p["conv_id"] for p in data["people"]} for m in data["moments"])
    first = client.get("/api/explore/year", params={"year": years[0]}).json()
    first_ids = {p["conv_id"] for p in first["new_people"]}
    assert first_ids, "every conversation is new in the first year"
    conn.close()
    assert client.get("/api/explore/year", params={"year": "1999"}).status_code == 404
    assert client.get("/api/explore/year", params={"year": "20xx"}).status_code == 422
