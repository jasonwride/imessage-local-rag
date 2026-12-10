"""The Photos gallery: /api/media and its files (synthetic data only)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from imrag.config import Config
from imrag.db import open_app_db


def _caption(conn, content_hash: str, model: str, prompt: str, text: str) -> None:  # type: ignore[no-untyped-def]
    conn.execute(
        "INSERT INTO captions VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0.0, 0)",
        (f"{content_hash}|{model}|{prompt}", content_hash, model, prompt, text),
    )


def test_media_gallery_lists_filters_and_serves_files(dash_cfg: Config) -> None:
    from imrag.dashboard.api import create_app
    from imrag.dashboard.media import reading_sources

    model = dash_cfg.model("captioner").name
    conn = open_app_db(dash_cfg.paths.app_db)
    media = conn.execute(
        "SELECT a.att_id, a.kind, a.on_disk, a.filename FROM attachments a "
        "WHERE a.kind IN ('image', 'video', 'audio') AND a.is_sticker = 0 ORDER BY a.att_id").fetchall()
    on_disk = [row for row in media if row[2]]
    jpeg = next(row for row in on_disk if row[1] == "image" and row[3].endswith(".jpeg"))
    tiff = next(row for row in on_disk if row[1] == "image" and row[3].endswith(".tiff"))
    video = next(row for row in on_disk if row[1] == "video")
    voice = next(row for row in on_disk if row[1] == "audio")
    for att_id, name in ((jpeg[0], "photo"), (video[0], "clip")):
        conn.execute("UPDATE attachments SET content_hash = ? WHERE att_id = ?", (name, att_id))
    _caption(conn, "photo", model, "v1", "A dog asleep on a beach towel")
    _caption(conn, "photo", "apple-vision", "v1", "Text: BEACH CLUB")
    _caption(conn, "photo", "some-other-model", "v1", "never shown")
    _caption(conn, "clip", model, "v1", "A birthday cake with candles")
    _caption(conn, "clip", model, "sound-v1", "(no speech)")
    conn.commit()
    conn.close()

    assert [by for _, _, by in reading_sources(dash_cfg)] == ["model", "apple", "sound"]
    client = TestClient(create_app(dash_cfg))

    page = client.get("/api/media", params={"limit": 500}).json()
    assert page["total"] == len(on_disk) and page["icloud_only"] == len(media) - len(on_disk)
    assert sum(page["kinds"].values()) == page["total"] == sum(page["years"].values())
    assert [i["ts"] for i in page["items"]] == sorted((i["ts"] for i in page["items"]), reverse=True)
    assert all(i["on_disk"] for i in page["items"])
    with_icloud = client.get("/api/media", params={"icloud": True}).json()
    assert with_icloud["total"] == len(media) and with_icloud["icloud_only"] == 0

    # Search covers every reading; readings come in display order and "(no speech)" is left out.
    found = client.get("/api/media", params={"q": "dog CLUB"}).json()
    assert [i["att_id"] for i in found["items"]] == [jpeg[0]]
    assert [(r["by"], r["text"]) for r in found["items"][0]["readings"]] == [
        ("model", "A dog asleep on a beach towel"), ("apple", "Text: BEACH CLUB")]
    clip = client.get("/api/media", params={"q": "cake"}).json()["items"]
    assert [i["att_id"] for i in clip] == [video[0]] and len(clip[0]["readings"]) == 1
    assert client.get("/api/media", params={"q": "never shown"}).json()["total"] == 0

    voices = client.get("/api/media", params={"kind": "audio"}).json()
    assert voices["total"] == page["kinds"]["audio"] and voices["kinds"] == page["kinds"]
    year = next(iter(page["years"]))
    assert client.get("/api/media", params={"year": year}).json()["total"] == page["years"][year]
    conv = page["items"][0]["conv_id"]
    assert all(i["conv_id"] == conv for i in client.get("/api/media", params={"conv_id": conv}).json()["items"])

    # Files: JPEG as is, TIFF converted, thumbnails cached; nothing for voice thumbnails or missing files.
    original = client.get(f"/api/media/{jpeg[0]}/file")
    assert original.status_code == 200 and original.headers["content-type"] == "image/jpeg"
    converted = client.get(f"/api/media/{tiff[0]}/file")
    assert converted.status_code == 200 and converted.content[:3] == b"\xff\xd8\xff"
    small = client.get(f"/api/media/{jpeg[0]}/thumb")
    assert small.status_code == 200 and small.headers["content-type"] in ("image/jpeg", "image/png")
    assert list((dash_cfg.paths.app_db.parent / "cache" / "thumbs").iterdir())
    assert client.get(f"/api/media/{voice[0]}/thumb").status_code == 404
    missing = next(row for row in media if not row[2])
    assert client.get(f"/api/media/{missing[0]}/file").status_code == 404


def test_media_files_outside_the_attachments_folder_are_never_served(dash_cfg: Config) -> None:
    from imrag.dashboard.api import create_app

    conn = open_app_db(dash_cfg.paths.app_db)
    att_id = conn.execute("SELECT att_id FROM attachments WHERE kind = 'image' AND on_disk = 1").fetchone()[0]
    conn.execute("UPDATE attachments SET filename = ? WHERE att_id = ?", (str(dash_cfg.paths.app_db), att_id))
    conn.execute("UPDATE attachments SET filename = '~/Library/Messages/Attachments/../../../../etc/hosts' "
                 "WHERE att_id = (SELECT att_id FROM attachments WHERE kind = 'image' AND att_id != ? LIMIT 1)",
                 (att_id,))
    conn.commit()
    other = conn.execute("SELECT att_id FROM attachments WHERE filename LIKE '%etc/hosts'").fetchone()[0]
    conn.close()
    client = TestClient(create_app(dash_cfg))
    assert client.get(f"/api/media/{att_id}/file").status_code == 404
    assert client.get(f"/api/media/{other}/file").status_code == 404
    assert client.get("/api/media/999999/thumb").status_code == 404
