"""Pure functions that turn one raw chat.db row into normalized fields.

Everything here is side-effect free so each messy case (tapbacks, edits,
unsends, attachment-only rows, ...) can be unit-tested in isolation.
"""

from __future__ import annotations

import plistlib
import re
from dataclasses import dataclass, field
from typing import Any

from imrag.ingest.apple_time import apple_to_unix
from imrag.ingest.typedstream import decode_attributed_body

# --- Tapbacks ---------------------------------------------------------------
# associated_message_type: 2000-2007 adds a tapback, 3000-3007 removes it.
_TAPBACK_KINDS = {
    0: "love", 1: "like", 2: "dislike", 3: "laugh",
    4: "emphasize", 5: "question", 6: "emoji", 7: "sticker",
}
TAPBACK_EMOJI = {
    "love": "❤️", "like": "👍", "dislike": "👎", "laugh": "😂",
    "emphasize": "‼️", "question": "❓", "sticker": "🏷️",
}
_STICKER_ON_MESSAGE = 1000

# associated_message_guid looks like "p:0/<guid>" (part 0 of a message) or "bp:<guid>".
_TARGET_GUID = re.compile(r"^(?:p:(\d+)/|bp:)?(.+)$")

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class Tapback:
    target_guid: str
    target_part: int
    kind: str
    emoji: str | None
    is_removal: bool


def parse_tapback(
    associated_type: int | None, associated_guid: str | None, emoji: str | None
) -> Tapback | None:
    """Return a Tapback if this row is a reaction add/remove, else None."""
    if not associated_type or not associated_guid:
        return None
    if 2000 <= associated_type <= 2007:
        is_removal, code = False, associated_type - 2000
    elif 3000 <= associated_type <= 3007:
        is_removal, code = True, associated_type - 3000
    else:
        return None
    match = _TARGET_GUID.match(associated_guid)
    if match is None:  # cannot happen with the pattern above, but keep mypy and readers calm
        return None
    kind = _TAPBACK_KINDS[code]
    return Tapback(
        target_guid=match.group(2),
        target_part=int(match.group(1) or 0),
        kind=kind,
        emoji=emoji if kind == "emoji" else TAPBACK_EMOJI.get(kind),
        is_removal=is_removal,
    )


# --- Attachments ------------------------------------------------------------
_UTI_KINDS = (
    ("image", ("public.jpeg", "public.png", "public.heic", "public.heif", "com.compuserve.gif",
               "public.tiff", "public.webp", "com.apple.live-photo")),
    ("video", ("com.apple.quicktime-movie", "public.mpeg-4", "public.movie")),
    ("audio", ("com.apple.coreaudio-format", "public.audio", "public.mp3", "com.apple.m4a-audio")),
    ("pdf", ("com.adobe.pdf",)),
    ("contact", ("public.vcard",)),
)


def attachment_kind(mime_type: str | None, uti: str | None) -> str:
    """Bucket an attachment into image | video | audio | pdf | contact | location | file."""
    mime = (mime_type or "").lower()
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    if mime == "application/pdf":
        return "pdf"
    if mime in ("text/vcard", "text/x-vcard", "text/directory"):
        return "contact"
    if mime == "text/x-vlocation":
        return "location"
    uti_value = (uti or "").lower()
    for kind, utis in _UTI_KINDS:
        if uti_value in utis:
            return kind
    return "file"


# --- Text -------------------------------------------------------------------
def clean_text(text: str | None) -> str:
    """Strip attachment placeholders, control characters and outer whitespace."""
    if not text:
        return ""
    text = text.replace("\ufffc", "").replace("\ufeff", "")
    return _CONTROL_CHARS.sub("", text).strip()


def extract_text(text: str | None, attributed_body: bytes | None) -> tuple[str, str]:
    """Return (clean_text, source) where source says where the text came from.

    source: "text" (plain column) | "attributed_body" (decoded blob)
          | "decode_failed" (blob present but unreadable) | "none" (no text at all)
    """
    cleaned = clean_text(text)
    if cleaned:
        return cleaned, "text"
    if attributed_body:
        decoded = decode_attributed_body(attributed_body)
        if decoded is None:
            return "", "decode_failed"
        cleaned = clean_text(decoded)
        return (cleaned, "attributed_body") if cleaned else ("", "none")
    return "", "none"


# --- Edits and unsends ------------------------------------------------------
@dataclass(frozen=True)
class EditInfo:
    is_edited: bool = False
    is_unsent: bool = False
    history: list[dict[str, Any]] = field(default_factory=list)  # earlier versions, oldest first


def parse_edit_info(
    summary_info: bytes | None,
    date_edited: int | None,
    date_retracted: int | None,
    current_text: str,
) -> EditInfo:
    """Read edit/unsend state from `message_summary_info` (a binary plist).

    The plist's "ec" maps a message part to its list of versions (each with a
    typedstream body "t" and a date "d" in Apple seconds); "rp" lists parts
    that were unsent. A message counts as unsent when it was retracted and no
    text remains; a partial retraction of a multi-part message is an edit.
    """
    info: dict[str, Any] = {}
    if summary_info:
        try:
            loaded = plistlib.loads(summary_info)
            if isinstance(loaded, dict):
                info = loaded
        except Exception:  # noqa: BLE001 - malformed plist: fall back to the date columns
            info = {}

    retracted_parts = info.get("rp") or []
    was_retracted = bool(date_retracted) or bool(retracted_parts)
    if was_retracted and not current_text:
        return EditInfo(is_unsent=True)

    history: list[dict[str, Any]] = []
    versions = info.get("ec") or {}
    if isinstance(versions, dict):
        for part in sorted(versions, key=str):
            for event in versions[part] or []:
                if not isinstance(event, dict):
                    continue
                body = event.get("t")
                text = clean_text(decode_attributed_body(body)) if isinstance(body, bytes) else ""
                if text and text != current_text:
                    history.append({"ts": apple_to_unix(event.get("d")), "text": text})

    is_edited = bool(date_edited) or bool(history) or was_retracted
    return EditInfo(is_edited=is_edited, history=history)


# --- Classification ---------------------------------------------------------
_SYSTEM_EVENTS = {1: "member_change", 2: "group_rename", 3: "group_action"}


def system_event(item_type: int | None, group_action_type: int | None) -> str | None:
    """Name the group/system event for a non-message row (item_type != 0)."""
    if not item_type:
        return None
    if item_type == 1:
        return "member_removed" if group_action_type == 1 else "member_added"
    return _SYSTEM_EVENTS.get(item_type, "other")


def is_app_bubble(balloon_bundle_id: str | None) -> bool:
    """True for iMessage-app bubbles other than link previews."""
    return bool(balloon_bundle_id) and "URLBalloonProvider" not in (balloon_bundle_id or "")


def classify_kind(
    *,
    text: str,
    n_visible_attachments: int,
    item_type: int | None,
    associated_type: int | None,
    is_unsent: bool,
    is_audio_message: bool,
    balloon_bundle_id: str | None,
) -> str:
    """Decide what a (non-tapback) row is. Order matters: first match wins.

    An iMessage-app bubble (a game move, a payment, a poll, a shared location)
    is "app" even when it has text: that text is the app's caption ("8 Ball"),
    not something a person typed, and thousands of identical captions would
    drown real conversation in the index. Link previews are the exception:
    their text is the URL the person sent.
    """
    if associated_type == _STICKER_ON_MESSAGE:
        return "sticker"
    if item_type:
        return "system"
    if is_unsent:
        return "unsent"
    if is_app_bubble(balloon_bundle_id):
        return "app"
    if text:
        return "text"
    if n_visible_attachments or is_audio_message:
        return "attachment"
    return "empty"
