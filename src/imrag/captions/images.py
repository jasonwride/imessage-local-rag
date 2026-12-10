"""Getting a photo ready to show a vision model: JPEG or PNG, at most `max_px` on its long side.

Small JPEGs and PNGs are sent as they are. Everything else (HEIC, GIF,
TIFF, WebP, or a full-size phone photo) is converted with macOS's built-in
`sips` into a JPEG in a private temporary directory, which is deleted as
soon as the bytes are read. The original file is only ever read.

`sips -Z` also enlarges small pictures, so the size is checked first and
the resize is asked for only when the picture is too big.
"""

from __future__ import annotations

import io
import re
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

SIPS = "/usr/bin/sips"
_DIMENSION = re.compile(r"pixel(Width|Height):\s*(\d+)")
_SIPS_TIMEOUT_S = 60


class ImageError(Exception):
    """The file could not be read or converted. Messages never include the path."""


@dataclass(frozen=True)
class PreparedImage:
    data: bytes
    converted: bool


def sniff_format(data: bytes) -> str:
    """'jpeg' | 'png' | 'other', from the first bytes of the file."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return "other"


def _sips(*args: str) -> str:
    try:
        result = subprocess.run(
            [SIPS, *args], capture_output=True, text=True, timeout=_SIPS_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageError(f"sips could not run ({type(exc).__name__})") from None
    if result.returncode != 0:
        raise ImageError(f"sips could not read the image (exit {result.returncode})")
    return result.stdout


def pixel_size(path: Path) -> tuple[int, int]:
    """(width, height) as sips reads it; works for every format sips understands."""
    found = dict(_DIMENSION.findall(_sips("-g", "pixelWidth", "-g", "pixelHeight", str(path))))
    if "Width" not in found or "Height" not in found:
        raise ImageError("sips reported no image size")
    return int(found["Width"]), int(found["Height"])


def prepare_image(path: Path, max_px: int = 1024) -> PreparedImage:
    """Read `path` and return JPEG/PNG bytes no larger than `max_px` on the long side."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ImageError(f"file could not be read ({type(exc).__name__})") from None
    width, height = pixel_size(path)
    too_big = max(width, height) > max_px
    if sniff_format(data) in ("jpeg", "png") and not too_big:
        return PreparedImage(data, converted=False)
    with tempfile.TemporaryDirectory(prefix="imrag-photo-") as tmp:
        out = Path(tmp) / "image.jpg"
        resize = ["-Z", str(max_px)] if too_big else []
        _sips("-s", "format", "jpeg", "-s", "formatOptions", "85", *resize, str(path), "--out", str(out))
        if not out.exists():
            raise ImageError("sips produced no output")
        return PreparedImage(out.read_bytes(), converted=True)


def prepare_video(path: Path, max_px: int = 1024) -> PreparedImage:
    """One still frame of a video, made by macOS's Quick Look (`qlmanage`), as a PNG."""
    with tempfile.TemporaryDirectory(prefix="imrag-video-") as tmp:
        try:
            # No captured output: Quick Look's helpers can keep a pipe open after a timeout kill.
            subprocess.run(["qlmanage", "-t", "-s", str(max_px), "-o", tmp, str(path)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ImageError(f"qlmanage failed ({type(exc).__name__})") from None
        frames = list(Path(tmp).glob("*.png"))
        if not frames:
            raise ImageError("qlmanage made no frame")
        return PreparedImage(frames[0].read_bytes(), converted=True)


AUDIO_PIECE_S = 30  # the audio model hears up to about 30 seconds at a time


def prepare_audio(path: Path, piece_s: int = AUDIO_PIECE_S) -> list[bytes]:
    """A voice message as 16 kHz mono WAV pieces of up to `piece_s` seconds (macOS's `afconvert`)."""
    with tempfile.TemporaryDirectory(prefix="imrag-audio-") as tmp:
        out = Path(tmp) / "audio.wav"
        try:
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(path), str(out)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ImageError(f"afconvert failed ({type(exc).__name__})") from None
        if not out.exists():
            raise ImageError("afconvert made no audio")
        pieces = []
        with wave.open(str(out), "rb") as source:
            params = source.getparams()
            while frames := source.readframes(source.getframerate() * piece_s):
                buffer = io.BytesIO()
                with wave.open(buffer, "wb") as piece:
                    piece.setparams(params)
                    piece.writeframes(frames)
                pieces.append(buffer.getvalue())
        if not pieces:
            raise ImageError("the voice message is empty")
        return pieces
