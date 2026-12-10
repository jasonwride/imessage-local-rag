"""Unit tests for the pure parsing helpers (typedstream, dates, tapbacks, edits, handles)."""

from __future__ import annotations

import plistlib

import pytest

from imrag.fixture.typedstream_encode import encode_attributed_body
from imrag.ingest.apple_time import APPLE_EPOCH_UNIX, apple_to_unix, unix_to_apple_ns
from imrag.ingest.contacts import ContactBook, normalize_handle
from imrag.ingest.parse import (
    attachment_kind,
    classify_kind,
    clean_text,
    extract_text,
    parse_edit_info,
    parse_tapback,
    system_event,
)
from imrag.ingest.typedstream import decode_attributed_body
from imrag.log import redact


# --- typedstream --------------------------------------------------------------
@pytest.mark.parametrize("mutable", [False, True])
@pytest.mark.parametrize(
    "text",
    [
        "hi",
        "dinner at 7:30? 🍝",
        "x" * 127,  # largest single-byte length
        "y" * 128,  # first 2-byte length
        "z" * 40_000,  # 4-byte length
        "multi\nline\nmessage with ünïcödé and 日本語",
    ],
)
def test_attributed_body_round_trip(text: str, mutable: bool) -> None:
    assert decode_attributed_body(encode_attributed_body(text, mutable=mutable)) == text


def test_attachment_placeholder_is_removed() -> None:
    assert decode_attributed_body(encode_attributed_body("\ufffc")) == ""
    assert decode_attributed_body(encode_attributed_body("\ufffclook at this")) == "look at this"


@pytest.mark.parametrize(
    "blob",
    [None, b"", b"not a typedstream", b"\x04\x0bstreamtyped\x81\xe8\x03 garbage",
     encode_attributed_body("truncated message")[:70]],
)
def test_unreadable_blobs_return_none(blob: bytes | None) -> None:
    assert decode_attributed_body(blob) is None


# --- dates ----------------------------------------------------------------------
def test_apple_time_seconds_and_nanoseconds() -> None:
    unix = 1_700_000_000
    assert apple_to_unix(unix - APPLE_EPOCH_UNIX) == unix  # old rows: seconds
    assert apple_to_unix(unix_to_apple_ns(unix)) == unix  # modern rows: nanoseconds
    assert apple_to_unix(0) is None
    assert apple_to_unix(None) is None


# --- text -----------------------------------------------------------------------
def test_extract_text_sources() -> None:
    blob = encode_attributed_body("from the blob")
    assert extract_text("plain", blob) == ("plain", "text")
    assert extract_text(None, blob) == ("from the blob", "attributed_body")
    assert extract_text("\ufffc", blob) == ("from the blob", "attributed_body")
    assert extract_text(None, b"\x04\x0bstreamtyped broken") == ("", "decode_failed")
    assert extract_text(None, encode_attributed_body("\ufffc")) == ("", "none")
    assert extract_text("   ", None) == ("", "none")


def test_clean_text_strips_control_characters() -> None:
    assert clean_text("  a\x00b\x07c\ufffc  ") == "abc"
    assert clean_text("line one\nline two") == "line one\nline two"


# --- tapbacks -------------------------------------------------------------------
def test_parse_tapback_add_remove_and_targets() -> None:
    add = parse_tapback(2001, "p:0/ABC-123", None)
    assert add is not None
    assert (add.kind, add.target_guid, add.target_part, add.is_removal) == ("like", "ABC-123", 0, False)

    removal = parse_tapback(3000, "bp:ABC-123", None)
    assert removal is not None
    assert (removal.kind, removal.target_guid, removal.is_removal) == ("love", "ABC-123", True)

    part = parse_tapback(2003, "p:2/ABC-123", None)
    assert part is not None and part.target_part == 2

    emoji = parse_tapback(2006, "p:0/ABC-123", "🔥")
    assert emoji is not None and (emoji.kind, emoji.emoji) == ("emoji", "🔥")


@pytest.mark.parametrize("associated_type", [0, None, 2, 3, 1000])
def test_non_tapback_rows(associated_type: int | None) -> None:
    assert parse_tapback(associated_type, "p:0/ABC", None) is None


# --- edits ----------------------------------------------------------------------
def _summary(versions: list[str]) -> bytes:
    events = [{"d": 700_000_000.0 + i, "t": encode_attributed_body(v)} for i, v in enumerate(versions)]
    return plistlib.dumps({"ec": {"0": events}, "ep": [0]}, fmt=plistlib.FMT_BINARY)


def test_edit_history_keeps_earlier_versions_only() -> None:
    info = parse_edit_info(_summary(["teh plan", "the plan"]), 1, 0, "the plan")
    assert info.is_edited and not info.is_unsent
    assert [h["text"] for h in info.history] == ["teh plan"]
    assert info.history[0]["ts"] == 700_000_000 + APPLE_EPOCH_UNIX


def test_unsent_message() -> None:
    summary = plistlib.dumps({"rp": [0]}, fmt=plistlib.FMT_BINARY)
    assert parse_edit_info(summary, 5, 5, "").is_unsent
    # One part of a multi-part message retracted, text remains: that is an edit.
    partial = parse_edit_info(summary, 5, 0, "still here")
    assert partial.is_edited and not partial.is_unsent


def test_edit_info_survives_garbage() -> None:
    assert parse_edit_info(b"not a plist", 0, 0, "x") == parse_edit_info(None, 0, 0, "x")
    assert parse_edit_info(b"not a plist", 9, 0, "x").is_edited


# --- classification -------------------------------------------------------------
def test_classify_kind_precedence() -> None:
    base = dict(text="", n_visible_attachments=0, item_type=0, associated_type=0, is_unsent=False,
                is_audio_message=False, balloon_bundle_id=None)
    assert classify_kind(**{**base, "text": "hi"}) == "text"
    assert classify_kind(**{**base, "n_visible_attachments": 2}) == "attachment"
    assert classify_kind(**{**base, "is_audio_message": True}) == "attachment"
    assert classify_kind(**{**base, "balloon_bundle_id": "com.example"}) == "app"
    # An app bubble's caption is not typed text; a link preview's URL is.
    assert classify_kind(**{**base, "balloon_bundle_id": "com.example", "text": "8 Ball"}) == "app"
    preview = "com.apple.messages.URLBalloonProvider"
    assert classify_kind(**{**base, "balloon_bundle_id": preview, "text": "https://example.com"}) == "text"
    assert classify_kind(**base) == "empty"
    assert classify_kind(**{**base, "is_unsent": True}) == "unsent"
    assert classify_kind(**{**base, "item_type": 2, "text": "ignored"}) == "system"
    assert classify_kind(**{**base, "associated_type": 1000, "n_visible_attachments": 1}) == "sticker"


def test_system_events() -> None:
    assert system_event(0, 0) is None
    assert system_event(2, 0) == "group_rename"
    assert system_event(1, 0) == "member_added"
    assert system_event(1, 1) == "member_removed"
    assert system_event(9, 0) == "other"


@pytest.mark.parametrize(
    ("mime", "uti", "expected"),
    [
        ("image/heic", None, "image"),
        ("video/mp4", None, "video"),
        ("audio/amr", None, "audio"),
        ("application/pdf", None, "pdf"),
        ("text/vcard", None, "contact"),
        ("text/x-vlocation", None, "location"),
        (None, "public.png", "image"),
        (None, "com.apple.quicktime-movie", "video"),
        (None, None, "file"),
        ("application/zip", "public.zip-archive", "file"),
    ],
)
def test_attachment_kind(mime: str | None, uti: str | None, expected: str) -> None:
    assert attachment_kind(mime, uti) == expected


# --- handles and contacts -------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("+15550100101", "5550100101"),
        ("(555) 010-0101", "5550100101"),
        ("1 555 010 0101", "5550100101"),
        ("+44 7911 123456", "7911123456"),
        ("07911 123456", "7911123456"),
        ("262966", "262966"),
        ("Maya.Patel@Example.com ", "maya.patel@example.com"),
        ("ACME-ALERTS", "acme-alerts"),
    ],
)
def test_normalize_handle(raw: str, normalized: str) -> None:
    assert normalize_handle(raw) == normalized


def test_contact_book_first_source_wins_and_overrides() -> None:
    book = ContactBook()
    book.add("+15550100101", "Maya Patel")
    book.add("555-010-0101", "Maya Patel")  # same name again: not a conflict
    book.add("5550100101", "Someone Else")
    assert book.lookup("+1 (555) 010-0101") == "Maya Patel"
    assert book.n_conflicts == 1
    book.add("5550100101", "Maya P.", override=True)
    assert book.lookup("+15550100101") == "Maya P."


# --- log redaction --------------------------------------------------------------
def test_redact_hides_content_keeps_shape() -> None:
    assert redact("Call me at 555-0199, ok?") == "xxxx xx xx 999-9999, xx?"
    assert redact(None) == "<none>"
    assert redact("a" * 100).endswith("…(+40)")
