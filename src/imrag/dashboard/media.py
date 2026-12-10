"""Photos, videos and voice messages: a gallery, with what the local models read from each.

`GET /api/media` lists attachments newest first, filtered by conversation, kind,
year and a search over the readings. Each item carries every reading this
project makes: the vision model's description, Apple Vision's text and labels,
and for videos and voice messages what is said. The gallery shows them even
before search uses them (`[chunking].captions`).

`/api/media/{att_id}/thumb` and `/file` send the attachment itself, from
Messages' own folder, to this page only: a small JPEG thumbnail (cached under
data/cache/thumbs/), the photo as JPEG (HEIC is converted, since most browsers
cannot show it), the video as is, and a voice message as AAC (browsers cannot
play Messages' .caf files). Files are read, never changed; only files under
Messages' attachments folder are ever served.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import anyio
import anyio.to_thread
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.responses import FileResponse, Response

from imrag.captions.images import ImageError, prepare_image, prepare_video, sniff_format
from imrag.captions.queue import NO_SPEECH
from imrag.config import Config
from imrag.dashboard.deps import Db
from imrag.dashboard.explore import require_built
from imrag.dashboard.explore_build import YearOf
from imrag.ingest.attachments import resolve_path

router = APIRouter(prefix="/api/media", tags=["media"])

MediaKind = Literal["image", "video", "audio"]
THUMB_PX = 480
FULL_PX = 2048
APPLE = "apple-vision|v1"


class Reading(BaseModel):
    by: Literal["model", "apple", "sound"] = Field(
        description="model: the vision/audio model's description or transcript; apple: Apple Vision's "
                    "text and labels; sound: what is said in a video")
    model: str
    text: str


class MediaItem(BaseModel):
    att_id: int
    msg_id: int
    conv_id: int
    conversation: str
    ts: int
    from_me: bool
    sender: str
    kind: MediaKind
    on_disk: bool = Field(description="False when the file is only in iCloud (nothing to show)")
    readings: list[Reading]


class MediaPage(BaseModel):
    total: int = Field(description="Items matching the filters, before limit/offset")
    kinds: dict[str, int] = Field(description="Matching items per kind (ignores the kind filter)")
    years: dict[str, int] = Field(description="Matching items per year (ignores the year filter)")
    icloud_only: int = Field(description="Matching items whose file is not on this Mac (left out unless asked)")
    items: list[MediaItem]


def reading_sources(cfg: Config) -> list[tuple[str, str, str]]:
    """(model, prompt version, kind of reading) for every reading the gallery shows, in display order."""
    section = cfg.section("captions")
    model = cfg.model("captioner").name
    version = str(section.get("prompt_version", "v1"))
    wanted = [f"{model}|{version}", APPLE, f"{model}|sound-{version}", *[str(s) for s in section.get("also", [])]]
    out: list[tuple[str, str, str]] = []
    for source in dict.fromkeys(wanted):
        name, _, prompt = source.partition("|")
        by = "sound" if prompt.startswith("sound-") else "apple" if name == APPLE.split("|")[0] else "model"
        out.append((name, prompt, by))
    return out


def readings_by_hash(conn: sqlite3.Connection, cfg: Config) -> dict[str, list[Reading]]:
    """content hash -> its readings, in reading_sources order."""
    out: dict[str, list[Reading]] = {}
    for model, prompt, by in reading_sources(cfg):
        for content_hash, caption in conn.execute(
            "SELECT content_hash, caption FROM captions WHERE model = ? AND prompt_version = ?", (model, prompt)
        ):
            if caption and caption != NO_SPEECH:
                out.setdefault(content_hash, []).append(Reading(by=by, model=model, text=caption))  # type: ignore[arg-type]
    return out


@router.get("", response_model=MediaPage)
def media(
    request: Request,
    conn: Db,
    conv_id: int | None = None,
    kind: MediaKind | None = None,
    year: Annotated[str | None, Query(pattern=r"^\d{4}$")] = None,
    q: Annotated[str | None, Query(max_length=200, description="Words to find in the readings")] = None,
    icloud: Annotated[bool, Query(description="Include items that are only in iCloud")] = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 60,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MediaPage:
    """Photos, videos and voice messages, newest first, with what the local models read from each.

    Returns attachment readings (message-derived text), like /api/search.
    """
    require_built(conn)
    cfg: Config = request.app.state.cfg
    meta = dict(conn.execute("SELECT key, value FROM dash_meta"))
    year_of = YearOf(ZoneInfo(json.loads(meta["timezone"])))
    my_name = json.loads(meta["my_name"])
    where, params = ["a.kind IN ('image', 'video', 'audio')", "a.is_sticker = 0"], []
    if conv_id is not None:
        where.append("m.conv_id = ?")
        params.append(conv_id)
    rows = conn.execute(
        "SELECT a.att_id, a.kind, a.on_disk, a.content_hash, m.msg_id, m.conv_id, m.ts, m.is_from_me, "
        "c.title, p.display_name FROM attachments a JOIN messages m ON m.guid = a.msg_guid "
        "JOIN conversations c ON c.conv_id = m.conv_id LEFT JOIN people p ON p.person_id = m.sender_id "
        f"WHERE {' AND '.join(where)} ORDER BY m.ts DESC, a.att_id",
        params,
    ).fetchall()
    readings = readings_by_hash(conn, cfg)
    words = (q or "").casefold().split()

    kinds: dict[str, int] = {}
    years: dict[str, int] = {}
    icloud_only = 0
    matched: list[tuple[sqlite3.Row, str]] = []
    for row in rows:
        found = readings.get(row["content_hash"] or "", [])
        if words:
            haystack = " ".join(r.text for r in found).casefold()
            if not all(word in haystack for word in words):
                continue
        if not row["on_disk"] and not icloud:
            icloud_only += 1
            continue
        item_year = year_of(row["ts"])
        if kind is None or row["kind"] == kind:
            years[item_year] = years.get(item_year, 0) + 1
        if year is None or item_year == year:
            kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
        if (kind is None or row["kind"] == kind) and (year is None or item_year == year):
            matched.append((row, item_year))

    items = [
        MediaItem(
            att_id=row["att_id"], msg_id=row["msg_id"], conv_id=row["conv_id"], conversation=row["title"],
            ts=row["ts"], from_me=bool(row["is_from_me"]),
            sender=my_name if row["is_from_me"] else (row["display_name"] or row["title"]),
            kind=row["kind"], on_disk=bool(row["on_disk"]), readings=readings.get(row["content_hash"] or "", []),
        )
        for row, _ in matched[offset:offset + limit]
    ]
    return MediaPage(total=len(matched), kinds=kinds, years=dict(sorted(years.items(), reverse=True)),
                     icloud_only=icloud_only, items=items)


def attachment_file(conn: sqlite3.Connection, cfg: Config, att_id: int) -> tuple[str, Path]:
    """(kind, path) of a photo, video or voice message on this Mac; 404 otherwise.

    Only files inside Messages' attachments folder are served, whatever chat.db says.
    """
    row = conn.execute(
        "SELECT kind, filename FROM attachments WHERE att_id = ? AND kind IN ('image', 'video', 'audio')", (att_id,)
    ).fetchone()
    path = resolve_path(row["filename"], cfg.paths.attachments_home) if row else None
    root = (cfg.paths.attachments_home / "Library" / "Messages" / "Attachments").resolve()
    if path is None or not path.resolve().is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "Not on this Mac")
    return row["kind"], path


def _cache_dir(cfg: Config, name: str) -> Path:
    folder = cfg.paths.app_db.parent / "cache" / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _cached(cfg: Config, name: str, path: Path, suffix: str) -> Path:
    """Where the converted copy of `path` lives (keyed by the file's path, size and time)."""
    stat = path.stat()
    key = hashlib.sha1(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:20]
    return _cache_dir(cfg, name) / f"{key}{suffix}"


_PRIVATE = {"Cache-Control": "private, max-age=86400"}
_converters: anyio.CapacityLimiter | None = None


async def _convert(work: Callable[[], bytes]) -> bytes:
    """Run a conversion (sips, Quick Look, afconvert) at most 4 at a time, off the request threads,
    so a page of 60 new thumbnails cannot hold up the other endpoints."""
    global _converters
    if _converters is None:
        _converters = anyio.CapacityLimiter(4)
    return await anyio.to_thread.run_sync(work, limiter=_converters)


def _write_once(out: Path, data: bytes) -> None:
    partial = out.with_suffix(out.suffix + ".part")
    partial.write_bytes(data)
    partial.replace(out)


@router.get("/{att_id}/thumb", response_class=Response, responses={200: {"content": {"image/jpeg": {}}}})
async def thumb(request: Request, conn: Db, att_id: int) -> Response:
    """A small JPEG of a photo or of a video's first frame (404 for voice messages)."""
    cfg: Config = request.app.state.cfg
    kind, path = attachment_file(conn, cfg, att_id)
    if kind == "audio":
        raise HTTPException(404, "Voice messages have no picture")
    out = _cached(cfg, "thumbs", path, ".jpg")
    if not out.exists():
        make = prepare_video if kind == "video" else prepare_image
        try:
            _write_once(out, await _convert(lambda: make(path, THUMB_PX).data))
        except ImageError as exc:
            raise HTTPException(422, f"Could not make a thumbnail ({exc})") from None
    media_type = "image/png" if sniff_format(out.read_bytes()[:16]) == "png" else "image/jpeg"
    return FileResponse(out, media_type=media_type, headers=_PRIVATE)


@router.get("/{att_id}/file", response_class=Response)
async def file(request: Request, conn: Db, att_id: int) -> Response:
    """The attachment in a form browsers can show: JPEG/PNG/GIF photos, the video file, AAC voice messages."""
    cfg: Config = request.app.state.cfg
    kind, path = attachment_file(conn, cfg, att_id)
    if kind == "video":
        return FileResponse(path, media_type="video/mp4" if path.suffix.lower() == ".mp4" else "video/quicktime",
                            headers=_PRIVATE)
    if kind == "audio":
        out = _cached(cfg, "voice", path, ".m4a")
        if not out.exists():
            _write_once(out, await _convert(lambda: _to_aac(path)))
        return FileResponse(out, media_type="audio/mp4", headers=_PRIVATE)
    with path.open("rb") as handle:
        head = handle.read(16)
    fmt = "gif" if head.startswith(b"GIF8") else sniff_format(head)
    if fmt in ("jpeg", "png", "gif"):
        return FileResponse(path, media_type=f"image/{fmt}", headers=_PRIVATE)
    try:
        data = await _convert(lambda: prepare_image(path, FULL_PX).data)  # HEIC, TIFF and the like, as JPEG
    except ImageError as exc:
        raise HTTPException(422, f"Could not convert the photo ({exc})") from None
    return Response(data, media_type="image/jpeg", headers=_PRIVATE)


def _to_aac(path: Path) -> bytes:
    """A voice message (Messages' .caf) as AAC in an .m4a, which browsers can play."""
    with tempfile.TemporaryDirectory(prefix="imrag-voice-") as tmp:
        made = Path(tmp) / "voice.m4a"
        try:
            subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(path), str(made)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise HTTPException(422, "Could not convert the voice message") from None
        if not made.exists():
            raise HTTPException(422, "Could not convert the voice message")
        return made.read_bytes()
