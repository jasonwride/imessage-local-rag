"""Extract the plain text from an iMessage `attributedBody` blob.

On modern macOS most rows in chat.db have `message.text = NULL` and keep the
text only inside `attributedBody`, an NSAttributedString serialized in Apple's
legacy "typedstream" format (NSArchiver). We do not need the whole object
graph — only the first NSString, which is the message text. Its layout is:

    ... "NSString" 01 94 84 01 2B <length> <utf-8 bytes> 86 ...
                               ^^ '+' marks a UTF-8 string value
    ("NSMutableString" ... "NSString" 01 95 84 01 2B ... is the mutable variant)

`<length>` is a typedstream integer: one byte if it is below 0x80, otherwise
a tag byte followed by a little-endian integer (0x81 = 2 bytes, 0x82 = 4 bytes).

This is a deliberately small pure-Python parser (no pyobjc dependency) so the
pipeline and its tests run anywhere. `decode_attributed_body` returns None
rather than raising when a blob does not look like this; the ingest pipeline
counts those as decode failures so the rate is visible.
"""

from __future__ import annotations

_HEADER = b"streamtyped"
_STRING_CLASS = b"NSString"
_UTF8_VALUE_TAG = b"\x84\x01+"  # "new type string of length 1: '+'" i.e. a UTF-8 value follows
_TAG_INT16 = 0x81
_TAG_INT32 = 0x82

# U+FFFC marks where an attachment sits inside the text; it is not content.
_OBJECT_REPLACEMENT = "\ufffc"


def _read_length(buf: bytes, pos: int) -> tuple[int, int] | None:
    """Read a typedstream integer at `pos`. Returns (value, next_pos) or None."""
    if pos >= len(buf):
        return None
    first = buf[pos]
    if first == _TAG_INT16:
        if pos + 3 > len(buf):
            return None
        return int.from_bytes(buf[pos + 1 : pos + 3], "little"), pos + 3
    if first == _TAG_INT32:
        if pos + 5 > len(buf):
            return None
        return int.from_bytes(buf[pos + 1 : pos + 5], "little"), pos + 5
    if first >= 0x80:  # any other tag byte here means this is not a plain length
        return None
    return first, pos + 1


def decode_attributed_body(blob: bytes | None) -> str | None:
    """Return the message text stored in `blob`, or None if it cannot be read.

    Attachment placeholder characters are removed, so an attachment-only
    message decodes to an empty string.
    """
    if not blob or _HEADER not in blob[:32]:
        return None

    class_pos = blob.find(_STRING_CLASS)
    if class_pos < 0:
        return None
    # The value tag follows the class name within a few bytes (version + back-reference).
    tag_pos = blob.find(_UTF8_VALUE_TAG, class_pos + len(_STRING_CLASS), class_pos + len(_STRING_CLASS) + 8)
    if tag_pos < 0:
        return None

    length_info = _read_length(blob, tag_pos + len(_UTF8_VALUE_TAG))
    if length_info is None:
        return None
    length, start = length_info
    end = start + length
    if end > len(blob):
        return None

    try:
        text = blob[start:end].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text.replace(_OBJECT_REPLACEMENT, "")
