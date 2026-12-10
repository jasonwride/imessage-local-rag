"""Photo captions: image preparation, the caption queue and its cache.

Pictures are drawn here with Pillow (a dev-only dependency) and placed where
the fixture's attachment rows say the files are. The "vision model" is the
fake backend, so nothing leaves the machine.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from imrag.captions import CaptionQueue, clean_caption
from imrag.captions.images import ImageError, PreparedImage, pixel_size, prepare_image, sniff_format
from imrag.config import Config
from imrag.db import open_app_db
from imrag.fixture import FixtureResult
from imrag.ingest.attachments import resolve_path
from imrag.ingest.pipeline import run_ingest
from imrag.llm import HostUnavailable, LLMError
from imrag.llm.fake import FakeGenerator

needs_sips = pytest.mark.skipif(shutil.which("sips") is None, reason="sips is macOS-only")


def picture(size: tuple[int, int], fmt: str, colour: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format=fmt)
    return buffer.getvalue()


# --- image preparation ------------------------------------------------------------
@needs_sips
def test_small_jpeg_and_png_are_sent_unchanged(tmp_path: Path) -> None:
    for fmt in ("JPEG", "PNG"):
        path = tmp_path / f"small.{fmt.lower()}"
        path.write_bytes(picture((640, 480), fmt))
        prepared = prepare_image(path, 1024)
        assert prepared == PreparedImage(path.read_bytes(), converted=False)


@needs_sips
def test_large_or_unusual_formats_become_a_shrunk_jpeg(tmp_path: Path) -> None:
    big = tmp_path / "big.png"
    big.write_bytes(picture((3000, 2000), "PNG"))
    gif = tmp_path / "small.gif"
    gif.write_bytes(picture((300, 200), "GIF"))
    tiff = tmp_path / "scan.tiff"
    tiff.write_bytes(picture((1500, 1500), "TIFF"))
    for path, expected in ((big, (1024, 683)), (gif, (300, 200)), (tiff, (1024, 1024))):
        prepared = prepare_image(path, 1024)
        assert prepared.converted and sniff_format(prepared.data) == "jpeg"
        out = tmp_path / "out.jpg"
        out.write_bytes(prepared.data)
        width, height = pixel_size(out)
        assert abs(width - expected[0]) <= 1 and abs(height - expected[1]) <= 1  # small pictures are not enlarged
    assert big.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"  # the original is untouched


@needs_sips
def test_heic_is_converted_and_corrupt_files_fail_cleanly(tmp_path: Path) -> None:
    source = tmp_path / "photo.png"
    source.write_bytes(picture((800, 600), "PNG"))
    heic = tmp_path / "photo.heic"
    subprocess.run(["sips", "-s", "format", "heic", str(source), "--out", str(heic)], capture_output=True, check=True)
    assert prepare_image(heic, 1024).converted

    broken = tmp_path / "IMG_secret_name.heic"
    broken.write_bytes(b"not an image at all")
    with pytest.raises(ImageError) as info:
        prepare_image(broken, 1024)
    assert "secret_name" not in str(info.value)  # errors never carry the path
    with pytest.raises(ImageError):
        prepare_image(tmp_path / "missing.jpg", 1024)


def test_clean_caption_is_one_line_capped_and_bracket_safe() -> None:
    caption, has_text = clean_caption(
        {"description": "A  receipt\non a table [blurry].", "text": "TOTAL $42.10\nThank you"}, 300
    )
    assert caption == "A receipt on a table (blurry). Text: TOTAL $42.10 Thank you" and has_text
    assert clean_caption({"description": "A dog.", "text": ""}, 300) == ("A dog", False)
    long, _ = clean_caption({"description": "word " * 100, "text": ""}, 60)
    assert len(long) == 60 and long.endswith("…")
    with pytest.raises(LLMError):
        clean_caption({"description": " ", "text": ""}, 300)
    with pytest.raises(LLMError):
        clean_caption({"unexpected": 1}, 300)


# --- the queue ---------------------------------------------------------------------
def place_photos(cfg: Config, files: list[bytes]) -> tuple[Config, list[int]]:
    """Put `files` where the first image attachments that are missing on disk should be,
    in a private copy of the fixture's home, then re-ingest. Returns the new config and att ids."""
    home = cfg.paths.data_dir / "home"
    shutil.copytree(cfg.paths.attachments_home, home)
    cfg = cfg.with_overrides({"paths": {"attachments_home": str(home)}})
    conn = open_app_db(cfg.paths.app_db)
    rows = conn.execute(
        "SELECT att_id, filename FROM attachments WHERE kind = 'image' AND is_sticker = 0 AND on_disk = 0 "
        "ORDER BY att_id LIMIT ?", (len(files),)
    ).fetchall()
    conn.close()
    assert len(rows) == len(files)
    for (_, filename), content in zip(rows, files, strict=True):
        path = resolve_path(filename, home)
        assert path is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    run_ingest(cfg)
    return cfg, [row[0] for row in rows]


def counting_captioner(cfg: Config) -> tuple[FakeGenerator, list[int]]:
    calls: list[int] = []

    def caption(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
        calls.append(len(images))
        return json.dumps({"description": f"a red square number {len(calls)}", "text": "GATE 4821"})

    return FakeGenerator(cfg.model("captioner"), image_responder=caption), calls


def queue_for(cfg: Config, generator: FakeGenerator, **kwargs: Any) -> CaptionQueue:
    kwargs.setdefault("video_preparer", passthrough)  # never run Quick Look on fixture files
    kwargs.setdefault("audio_preparer", lambda path: [path.read_bytes()])  # nor afconvert
    return CaptionQueue(cfg, open_app_db(cfg.paths.app_db), generator, **kwargs)


def passthrough(path: Path, max_px: int) -> PreparedImage:
    data = path.read_bytes()
    if data.startswith(b"broken"):
        raise ImageError("sips could not read the image (exit 13)")
    return PreparedImage(data, converted=False)


def test_queue_captions_files_on_disk_skips_the_rest_and_caches(cfg: Config) -> None:
    red, blue = picture((64, 64), "PNG"), picture((64, 64), "PNG", "blue")
    cfg, att_ids = place_photos(cfg, [red, blue, red, b"broken file"])  # the same picture twice
    generator, calls = counting_captioner(cfg)
    queue = queue_for(cfg, generator, preparer=passthrough)

    result = queue.run()
    conn = queue.conn
    media = "kind IN ('image', 'video', 'audio') AND is_sticker = 0 AND on_disk = 1"  # all media
    on_disk = conn.execute(f"SELECT COUNT(*) FROM attachments WHERE {media}").fetchone()[0]
    distinct = conn.execute(f"SELECT COUNT(DISTINCT content_hash) FROM attachments WHERE {media}").fetchone()[0]
    assert result["stopped"] == "finished"
    assert result["jobs"]["done"] == on_disk - 1 and result["jobs"]["failed"] == 1  # the broken file
    assert len(calls) == result["processed"]["done"] == result["captions"]["count"] == distinct - 1
    assert result["processed"]["cached"] == on_disk - distinct  # repeated pictures: captioned once
    assert result["captions"]["photos_sharing_a_caption"] == on_disk - distinct >= 2
    assert result["jobs"]["skipped"] == result["plan"]["skipped"] > 0  # not on disk: counted, not sent
    assert result["skipped_or_failed_by_reason"]["image: sips could not read the image (exit 13)"] == 1
    assert result["captions"]["with_visible_text"] == len(calls)

    hashes = [conn.execute("SELECT content_hash FROM attachments WHERE att_id = ?", (a,)).fetchone()[0] for a in att_ids]
    assert hashes[0] == hashes[2] and hashes[0] != hashes[1]

    # A second run makes no model calls; a new prompt version captions again but keeps the old ones.
    first = len(calls)
    again = queue.run()
    assert again["processed"] == {"done": 0, "cached": 0, "skipped": 0, "retry": 0, "failed": 0}
    assert len(calls) == first
    newer = queue_for(cfg.with_overrides({"captions": {"prompt_version": "v2"}}), generator, preparer=passthrough)
    assert newer.run()["processed"]["done"] == first and len(calls) == 2 * first
    assert conn.execute("SELECT COUNT(*) FROM captions").fetchone()[0] == 2 * first


def test_report_has_no_caption_text(cfg: Config) -> None:
    generator, _ = counting_captioner(cfg)
    result = queue_for(cfg, generator, preparer=passthrough).run()
    assert result["captions"]["count"] > 0
    blob = json.dumps(result)
    assert "red square" not in blob and "GATE" not in blob


def test_queue_waits_for_a_sleeping_host_and_gives_up_on_bad_replies(cfg: Config) -> None:
    cfg, _ = place_photos(cfg, [picture((64, 64), "PNG"), picture((64, 64), "PNG", "green")])
    replies = iter([HostUnavailable("asleep"), "not json", "still not json", "nope"])

    def flaky(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
        reply = next(replies, json.dumps({"description": "a square", "text": ""}))
        if isinstance(reply, Exception):
            raise reply
        return reply

    slept: list[float] = []
    up = iter([False, True])
    generator = FakeGenerator(cfg.model("captioner"), image_responder=flaky)
    queue = queue_for(cfg, generator, preparer=passthrough, host_is_up=lambda: next(up), sleep=slept.append)
    result = queue.run()
    assert slept == [60.0]  # waited once for the host, then carried on
    assert result["jobs"]["failed"] == 1 and "pending" not in result["jobs"]
    assert result["skipped_or_failed_by_reason"]["LLMError"] == 1  # error class only
    assert queue.retry_failed() == 1
    assert queue.run()["jobs"]["done"] == result["jobs"]["done"] + 1

    # With nowhere to wait (`--no-wait`), an unreachable host pauses the run instead.
    cfg2, _ = place_photos_again(cfg)

    def down(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
        raise HostUnavailable("off")

    paused = queue_for(cfg2, FakeGenerator(cfg.model("captioner"), image_responder=down), preparer=passthrough)
    assert paused.run(max_wait_s=0)["stopped"].startswith("paused")


def test_another_reader_does_not_reset_this_ones_progress_or_failures(cfg: Config) -> None:
    """Running a second reader in between (Apple Vision, the sound pass) used to make the first
    reader treat every photo as new and retry all its failures."""
    cfg, _ = place_photos(cfg, [picture((64, 64), "PNG"), picture((64, 64), "PNG", "blue")])
    calls: list[int] = []

    def flaky(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
        calls.append(1)
        return "not json" if len(calls) % 3 == 0 else json.dumps({"description": "a square", "text": ""})

    first = queue_for(cfg.with_overrides({"captions": {"max_attempts": 1}}),
                      FakeGenerator(cfg.model("captioner"), image_responder=flaky), preparer=passthrough)
    before = first.run()
    assert before["jobs"]["failed"] >= 1 and before["jobs"]["done"] >= 1
    other_cfg = cfg.with_overrides({"models": {"captioner": {"name": "other-reader"}}})
    other, _ = counting_captioner(other_cfg)
    assert queue_for(other_cfg, other, preparer=passthrough).run()["jobs"]["done"] >= 1

    calls.clear()
    after = first.run()
    assert after["plan"]["new"] == after["plan"]["requeued"] == 0 and calls == []
    assert after["jobs"] == before["jobs"]
    readers = first.conn.execute("SELECT COUNT(DISTINCT model) FROM caption_jobs").fetchone()[0]
    assert readers == 2


def place_photos_again(cfg: Config) -> tuple[Config, list[int]]:
    """One more picture on disk, for a test that needs a fresh pending job."""
    conn = open_app_db(cfg.paths.app_db)
    att_id, filename = conn.execute(
        "SELECT att_id, filename FROM attachments WHERE kind = 'image' AND is_sticker = 0 AND on_disk = 0 "
        "ORDER BY att_id LIMIT 1"
    ).fetchone()
    conn.close()
    path = resolve_path(filename, cfg.paths.attachments_home)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(picture((64, 64), "PNG", "yellow"))
    run_ingest(cfg)
    return cfg, [att_id]


def test_a_photo_downloaded_later_is_queued_and_an_evicted_one_keeps_its_caption(cfg: Config) -> None:
    cfg, (att_id,) = place_photos(cfg, [picture((64, 64), "PNG")])
    generator, calls = counting_captioner(cfg)
    queue = queue_for(cfg, generator, preparer=passthrough)
    skipped_before = queue.run()["jobs"]["skipped"]
    calls_before = len(calls)

    cfg, _ = place_photos_again(cfg)
    result = queue.run()
    assert result["plan"]["requeued"] == 1 and result["processed"]["done"] == 1
    assert result["jobs"]["skipped"] == skipped_before - 1

    # The first photo goes back to iCloud: its caption stays usable.
    conn = queue.conn
    filename = conn.execute("SELECT filename FROM attachments WHERE att_id = ?", (att_id,)).fetchone()[0]
    path = resolve_path(filename, cfg.paths.attachments_home)
    assert path is not None
    path.unlink()
    run_ingest(cfg)
    assert conn.execute("SELECT content_hash IS NOT NULL FROM attachments WHERE att_id = ?", (att_id,)).fetchone()[0]
    queue.run()
    assert conn.execute("SELECT status FROM caption_jobs WHERE att_id = ?", (att_id,)).fetchone()[0] == "done"
    assert len(calls) == calls_before + 1


# --- synthetic photos ----------------------------------------------------------------
def test_fixture_photos_have_their_answer_only_in_the_picture(cfg: Config, fixture_small: FixtureResult) -> None:
    from imrag.eval.dataset import load_items

    assert fixture_small.manifest["photos"] == 60
    truth = json.loads((fixture_small.root / "photo_truth.json").read_text())
    items = [item for item in load_items(fixture_small.eval_path) if item.kind == "photo"]
    assert len(items) == 66 and {item.split for item in items} == {"dev", "test"}

    conn = open_app_db(cfg.paths.app_db)
    for item in items:
        (guid,) = item.evidence_guids
        conv_id, ts = conn.execute("SELECT conv_id, ts FROM messages WHERE guid = ?", (guid,)).fetchone()
        filename, on_disk = conn.execute(
            "SELECT filename, on_disk FROM attachments WHERE msg_guid = ? AND kind = 'image'", (guid,)
        ).fetchone()
        assert on_disk == 1
        path = resolve_path(filename, cfg.paths.attachments_home)
        assert path is not None
        assert hashlib.sha256(path.read_bytes()).hexdigest() in truth  # the perfect caption is known
        # No message near the photo says the answer.
        nearby = " ".join(row[0] or "" for row in conn.execute(
            "SELECT text FROM messages WHERE conv_id = ? AND ts BETWEEN ? AND ?", (conv_id, ts - 3 * 3600, ts + 3 * 3600)
        ))
        if not item.qid.startswith("syn-photo-shapes"):  # counts and colours are too short to check this way
            assert not any(value.lower() in nearby.lower() for value in item.must_include), item.qid
    conn.close()


def test_a_perfect_captioner_puts_every_answer_in_a_caption(cfg: Config, fixture_small: FixtureResult) -> None:
    from imrag.eval.dataset import load_items
    from imrag.fixture.photos import truth_captioner

    truth = json.loads((fixture_small.root / "photo_truth.json").read_text())
    generator = FakeGenerator(cfg.model("captioner"), image_responder=truth_captioner(truth))
    result = queue_for(cfg, generator, preparer=passthrough).run()
    assert result["jobs"]["skipped"] > 4  # includes the four iCloud-only photos

    conn = open_app_db(cfg.paths.app_db)
    photos_done = conn.execute("SELECT COUNT(*) FROM caption_jobs j JOIN attachments a USING (att_id) "
                               "WHERE a.kind = 'image' AND j.status = 'done'").fetchone()[0]
    photo_captions = conn.execute("SELECT COUNT(DISTINCT c.cache_key) FROM caption_jobs j JOIN attachments a "
                                  "USING (att_id) JOIN captions c ON c.cache_key = j.result_key "
                                  "WHERE a.kind = 'image'").fetchone()[0]
    assert photos_done == 61 and photo_captions == 60  # one picture is forwarded
    for item in load_items(fixture_small.eval_path):
        if item.kind != "photo":
            continue
        caption = conn.execute(
            "SELECT c.caption FROM attachments a JOIN caption_jobs j USING (att_id) "
            "JOIN captions c ON c.cache_key = j.result_key WHERE a.msg_guid = ?", (item.evidence_guids[0],)
        ).fetchone()[0]
        assert all(value.lower() in caption.lower() for value in item.must_include), item.qid

    from imrag.captions.queue import score_against_truth

    perfect = score_against_truth(conn, truth, "fake-captioner", "v1")
    assert perfect == {"photos_scored": 60, "values_read": 1.0, "captions_with_invented_numbers": 0,
                       "invented_number_rate": 0.0}
    with conn:
        conn.execute("UPDATE captions SET caption = 'A sign. Text: GATE 99999'")
    sloppy = score_against_truth(conn, truth, "fake-captioner", "v1")
    assert sloppy["values_read"] < 0.1 and sloppy["captions_with_invented_numbers"] == 60
    conn.close()


# --- captions in the windows ---------------------------------------------------------
def test_attachment_text_uses_captions_for_captioned_photos_only() -> None:
    from imrag.chunking.render import attachment_text

    assert attachment_text("image,image,video") == "[2 photos] [video]"
    assert attachment_text("image,image,video", ["a red door"]) == "[photo: a red door] [photo] [video]"
    assert attachment_text("image", ["a", "b"]) == "[photo: a]"  # never more captions than photos
    assert attachment_text("video", ["stray"]) == "[video]"
    assert attachment_text("image,video", [("video", "a cat jumping"), ("image", "a cake")]) == (
        "[video: a cat jumping] [photo: a cake]")  # in the order of the captions given
    assert attachment_text("video,video", [("video", "fireworks")]) == "[video: fireworks] [video]"


def test_captions_switch_is_off_by_default_and_keeps_index_ids(cfg: Config) -> None:
    from zoneinfo import ZoneInfo

    from imrag.chunking import chunk_settings

    off = chunk_settings(cfg, ZoneInfo("UTC"))
    on = chunk_settings(cfg.with_overrides({"chunking": {"captions": True}}), ZoneInfo("UTC"))
    assert off.captions is None and "captions" not in off.manifest()
    assert on.captions == "fake-captioner|v1" and on.manifest()["captions"] == "fake-captioner|v1"
    assert on.chunker_id != off.chunker_id
    v2 = chunk_settings(cfg.with_overrides({"chunking": {"captions": True}, "captions": {"prompt_version": "v2"}}),
                        ZoneInfo("UTC"))
    assert v2.chunker_id != on.chunker_id  # an index never mixes caption styles


def captioned(cfg: Config, fixture_small: FixtureResult) -> Config:
    """Caption every fixture photo with the perfect fake captioner."""
    from imrag.fixture.photos import truth_captioner

    truth = json.loads((fixture_small.root / "photo_truth.json").read_text())
    generator = FakeGenerator(cfg.model("captioner"), image_responder=truth_captioner(truth))
    queue = queue_for(cfg, generator, preparer=passthrough)
    queue.run()
    queue.conn.close()
    return cfg


def test_captions_make_photo_questions_findable(cfg: Config, fixture_small: FixtureResult) -> None:
    from imrag.eval.dataset import load_items
    from imrag.eval.run import run_retrieval_eval
    from imrag.index import build_index
    from imrag.retrieval import RagEngine

    cfg = captioned(cfg, fixture_small)
    items = load_items(fixture_small.eval_path)
    photo = [item for item in items if item.kind == "photo"]
    other = [item for item in items if item.kind not in ("photo", "unanswerable")][:80]
    recall: dict[str, dict[str, float]] = {}
    chunks: dict[str, dict[str, Any]] = {}
    for label, switch in (("off", False), ("on", True)):
        variant = cfg.with_overrides({"chunking": {"captions": switch}, "retrieval": {"rerank": False}})
        chunks[label] = build_index(variant)
        engine = RagEngine.open(variant)
        try:
            recall[label] = {
                "photo": run_retrieval_eval(engine, photo, [5])["metrics"]["recall@5"],
                "other": run_retrieval_eval(engine, other, [5])["metrics"]["recall@5"],
            }
            if switch:
                windows = [row[0] for row in engine.store.conn.execute("SELECT text FROM chunks")]
                assert sum("[photo: " in text for text in windows) >= 60
        finally:
            engine.close()
    assert chunks["on"]["index_id"] != chunks["off"]["index_id"]
    assert recall["off"]["photo"] < 0.35 and recall["on"]["photo"] > recall["off"]["photo"] + 0.3, recall
    # Other questions may lose a little: some photos are deliberately on the same topics as text
    # facts (a wifi screenshot vs a wifi password typed out), so captions add competing windows.
    # With this bag-of-words fake it costs about 0.06; real models are measured in milestone 6.
    assert recall["off"]["other"] - recall["on"]["other"] <= 0.1, recall


def test_answer_context_shows_captions_when_the_index_has_them(cfg: Config, fixture_small: FixtureResult) -> None:
    from imrag.eval.dataset import load_items
    from imrag.index import build_index
    from imrag.retrieval import RagEngine
    from imrag.retrieval.answer import build_context
    from imrag.retrieval.search import Hit

    cfg = captioned(cfg, fixture_small)
    item = next(item for item in load_items(fixture_small.eval_path) if item.qid.startswith("syn-photo-gate_code"))
    for switch in (False, True):
        variant = cfg.with_overrides({"chunking": {"captions": switch}})
        build_index(variant)
        engine = RagEngine.open(variant)
        try:
            chunk_id = engine.store.conn.execute(
                "SELECT chunk_id FROM chunk_messages WHERE guid = ? LIMIT 1", (item.evidence_guids[0],)
            ).fetchone()[0]
            chunk = engine.store.get_chunks([chunk_id])[chunk_id]
            context, _ = build_context(engine.app, engine.store, [Hit(chunk, 1.0)], tz=engine.tz,
                                       my_name=engine.my_name, max_chars=10**6)
        finally:
            engine.close()
        assert (item.must_include[0] in context) is switch
        assert ("[photo: " in context) is switch


def test_two_caption_sources_are_combined_per_photo(cfg: Config) -> None:
    from dataclasses import replace

    from imrag.chunking import caption_source
    from imrag.chunking.render import caption_texts

    queue_for(cfg, FakeGenerator(cfg.model("captioner")), preparer=passthrough).run()
    apple = FakeGenerator(replace(cfg.model("captioner"), name="apple-vision"),
                          image_responder=lambda p, i, s: json.dumps({"description": "", "text": "READ BY APPLE"}))
    queue_for(cfg, apple, preparer=passthrough).run()
    conn = open_app_db(cfg.paths.app_db)
    one = caption_texts(conn, "fake-captioner|v1")
    both = caption_texts(conn, "fake-captioner|v1+apple-vision|v1")
    assert one.keys() == both.keys() and one
    for guid in one:
        assert [(k, c.split(" | ")[0]) for k, c in both[guid]] == one[guid]
        # Apple reads pictures, not voice messages
        assert all(c.endswith(" | Text: READ BY APPLE") for k, c in both[guid] if k != "audio")
    conn.close()
    cfg.raw.setdefault("captions", {})["also"] = ["apple-vision|v1"]
    assert caption_source(cfg) == "fake-captioner|v1+apple-vision|v1"


def test_voice_messages_are_transcribed_in_pieces_and_apple_leaves_them_alone(cfg: Config) -> None:
    from dataclasses import replace

    from imrag.chunking.render import attachment_text, caption_texts

    def responder(prompt: str, images: list[bytes], schema: Any) -> str:
        if "Transcribe" in prompt:
            return json.dumps({"text": "see you at seven"})
        return json.dumps({"description": "a photo", "text": ""})

    generator = FakeGenerator(cfg.model("captioner"), image_responder=responder)
    queue = queue_for(cfg, generator, preparer=passthrough, audio_preparer=lambda path: [b"part 1", b"part 2"])
    queue.run()
    conn = queue.conn
    voice = conn.execute("SELECT c.caption FROM caption_jobs j JOIN attachments a USING (att_id) "
                         "JOIN captions c ON c.cache_key = j.result_key WHERE a.kind = 'audio'").fetchall()
    assert voice and all(row[0] == "see you at seven see you at seven" for row in voice)  # two pieces joined
    found = [entry for entries in caption_texts(conn, "fake-captioner|v1").values() for entry in entries]
    assert ("audio", "see you at seven see you at seven") in found
    assert attachment_text("audio", [("audio", "hi there")]) == "[voice message: hi there]"

    # Apple Vision reads pictures only: it never queues, takes or drops the voice jobs.
    audio_jobs = "SELECT COUNT(*) FROM caption_jobs j JOIN attachments a USING (att_id) WHERE a.kind = 'audio' AND j.model = ?"
    before = conn.execute(audio_jobs, ("fake-captioner",)).fetchone()[0]
    apple = FakeGenerator(replace(cfg.model("captioner"), name="apple-vision", backend="apple"), image_responder=responder)
    queue_for(cfg, apple, preparer=passthrough).run()
    assert conn.execute(audio_jobs, ("fake-captioner",)).fetchone()[0] == before > 0


def test_afconvert_cuts_a_voice_message_into_pieces(tmp_path: Path) -> None:
    import shutil
    import subprocess
    import sys
    import wave

    from imrag.captions.images import prepare_audio

    if sys.platform != "darwin" or not shutil.which("say"):
        pytest.skip("needs macOS's say and afconvert")
    clip = tmp_path / "clip.aiff"
    subprocess.run(["say", "-o", str(clip), "one two three four five"], check=True)
    pieces = prepare_audio(clip, piece_s=1)
    assert len(pieces) >= 2
    with wave.open(io.BytesIO(pieces[0])) as first:
        assert (first.getframerate(), first.getnchannels()) == (16000, 1)


def test_media_questions_are_drafted_from_photo_readings_and_the_jury_sees_them(
    cfg: Config, fixture_small: FixtureResult
) -> None:
    import re

    from imrag.eval.dataset import eval_set_path, load_items
    from imrag.eval.jury import evidence_text, mechanical_checks
    from imrag.eval.propose import propose_candidates
    from imrag.index import build_index
    from imrag.retrieval import RagEngine

    def proposer(prompt: str, system: str | None, schema: Any) -> str:
        assert "[photo: ...]" in prompt  # the media rules are in the prompt
        numbered = re.findall(r"^\[(\d+)\] \S+ \S+ [^:]+: (.+)$", prompt, flags=re.MULTILINE)
        marker = re.compile(r"\[(?:photo|video|voice message): ([^\]]+)\]")
        media = next((int(n) for n, body in numbered if marker.search(body)), None)
        plain = next(int(n) for n, body in numbered if "[photo" not in body and "[voice" not in body)
        assert media is not None
        reading = marker.search(dict((int(n), b) for n, b in numbered)[media])
        assert reading is not None
        word = max(re.findall(r"[a-z]{4,}", reading.group(1).lower()), key=len)
        own = max(re.findall(r"[a-z]{3,}", dict((int(n), b) for n, b in numbered)[plain].lower()), key=len)
        return json.dumps({"pairs": [
            {"question": f"What was in the photo about {word} #{len(prompt)}?", "answer": word, "evidence": [media]},
            {"question": f"Something else #{len(prompt)}?", "answer": own, "evidence": [plain]},  # not media
        ]})

    variant = captioned(cfg, fixture_small).with_overrides({"chunking": {"captions": True}})
    build_index(variant)
    engine = RagEngine.open(variant)
    try:
        before = len(load_items(eval_set_path(variant)))
        stats = propose_candidates(variant, engine, FakeGenerator(variant.model("proposer"), proposer),
                                   n_chunks=3, per_chunk=2, seed=2, media=True)
        new = load_items(eval_set_path(variant))[before:]
        # every sampled window shows a reading; the pair about a plain message is dropped
        assert stats.chunks_sampled >= 1 and stats.kept == len(new) == stats.chunks_sampled
        assert stats.dropped_not_media == stats.chunks_sampled
        assert new and all(item.kind in ("photo", "voice") for item in new)
        for item in new:  # the jury reads the media the way the index does, so the answer is in evidence
            assert re.search(r"\[(photo|video|voice message): ", evidence_text(engine.app, item, engine))
            assert "answer_not_in_evidence" not in mechanical_checks(engine, item)
    finally:
        engine.close()


def test_the_sound_pass_adds_what_people_say_in_videos(cfg: Config) -> None:
    from imrag.chunking.render import caption_texts

    def bucket(data: bytes) -> int:
        return hashlib.sha1(data).digest()[0] % 3

    def responder(prompt: str, images: list[bytes], schema: Any) -> str:
        if "sound track" in prompt:  # some clips "has" someone talking
            return json.dumps({"text": "happy birthday" if bucket(images[0]) == 1 else ""})
        return json.dumps({"description": "a cake", "text": ""})

    generator = FakeGenerator(cfg.model("captioner"), image_responder=responder)
    queue_for(cfg, generator, preparer=passthrough, video_preparer=passthrough).run()

    silent: set[str] = set()

    def sound_of(path: Path) -> list[bytes]:
        data = path.read_bytes()
        if bucket(data) == 0:
            silent.add(str(path))
            raise ImageError("no audio track")
        return [data]

    sound = queue_for(cfg.with_overrides({"captions": {"video_sound": True}}), generator,
                      preparer=passthrough, audio_preparer=sound_of)
    assert sound.settings.prompt_version == "sound-v1" and sound.kinds == ("video",)
    result = sound.run()
    conn = sound.conn
    assert result["processed"]["skipped"] >= len(silent) > 0  # no sound track: skipped, not failed
    assert not result["skipped_or_failed_by_reason"].get("audio", 0)

    both = caption_texts(conn, "fake-captioner|v1+fake-captioner|sound-v1")
    videos = [c for entries in both.values() for k, c in entries if k == "video"]
    assert videos and all(c.startswith("a cake") for c in videos)
    said = [c for c in videos if " | Said: happy birthday" in c]
    assert said and len(said) < len(videos)  # silent clips add nothing, not "(no speech)"
    assert not any("(no speech)" in c for c in videos)
    photos = [c for entries in both.values() for k, c in entries if k == "image"]
    assert photos and not any("Said:" in c for c in photos)  # photos have no sound pass
