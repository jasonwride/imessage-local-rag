"""Build `attributedBody` blobs for the synthetic fixture.

These follow the byte layout of real NSArchiver output for an
NSAttributedString holding one run of text, in both the immutable and the
mutable (NSMutableAttributedString / NSMutableString) flavours that appear
in real chat.db files. The decoder lives in imrag/ingest/typedstream.py.
"""

from __future__ import annotations

_PREFIX = b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84"
_IMMUTABLE = (
    b"\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84"
    b"\x08NSString\x01\x94\x84\x01+"
)
_MUTABLE = (
    b"\x19NSMutableAttributedString\x00\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00"
    b"\x85\x92\x84\x84\x84\x0fNSMutableString\x01\x84\x84\x08NSString\x01\x95\x84\x01+"
)
_ATTRIBUTES = (
    b"\x92\x84\x84\x84\x0cNSDictionary\x00\x94\x84\x01i\x01\x92\x84\x96\x96"
    b"\x1d__kIMMessagePartAttributeName\x86\x92\x84\x84\x84\x08NSNumber\x00\x84\x84\x07NSValue\x00"
    b"\x94\x84\x01*\x84\x99\x99\x00\x86\x86\x86"
)


def _typedstream_int(value: int) -> bytes:
    if value < 0x80:
        return bytes([value])
    if value < 0x8000:
        return b"\x81" + value.to_bytes(2, "little")
    return b"\x82" + value.to_bytes(4, "little")


def encode_attributed_body(text: str, *, mutable: bool = False) -> bytes:
    """Serialize `text` the way Messages stores it in `attributedBody`."""
    data = text.encode("utf-8")
    utf16_length = len(text.encode("utf-16-le")) // 2
    return (
        _PREFIX
        + (_MUTABLE if mutable else _IMMUTABLE)
        + _typedstream_int(len(data))
        + data
        + b"\x86\x84\x02iI\x01"
        + _typedstream_int(utf16_length)
        + _ATTRIBUTES
    )
