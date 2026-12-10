"""Apple Vision as a captioner (macOS only): reads text from a generated picture."""

from __future__ import annotations

import io
import json
import sys

import pytest

from imrag.config import ModelSpec
from imrag.llm.apple import AppleVisionGenerator, as_caption
from imrag.llm.base import LLMError

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Apple Vision exists only on macOS")


def picture_with_text(text: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (900, 300), "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 64)
    except OSError:
        font = ImageFont.load_default(size=64)
    draw.text((40, 110), text, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_apple_vision_reads_text_and_answers_like_a_captioner() -> None:
    pytest.importorskip("Vision")
    spec = ModelSpec(role="captioner", backend="apple", name="apple-vision", host_key="", host_url="")
    reply = json.loads(AppleVisionGenerator(spec).generate("ignored", images=[picture_with_text("GATE CODE 4821")]))
    assert set(reply) == {"description", "text"}
    assert "4821" in reply["text"] and "GATE" in reply["text"].upper()
    with pytest.raises(LLMError):
        AppleVisionGenerator(spec).generate("no image")


def test_low_confidence_readings_are_dropped() -> None:
    reading = {"lines": [("SALE 50%", 0.9), ("smudge", 0.1)], "labels": [("dog", 0.9), ("cat", 0.05)], "faces": 2}
    assert as_caption(reading) == {"description": "dog, 2 faces", "text": "SALE 50%"}


def test_a_hung_reader_times_out_and_the_next_picture_gets_a_fresh_helper() -> None:
    pytest.importorskip("Vision")
    spec = ModelSpec(role="captioner", backend="apple", name="apple-vision", host_key="", host_url="")
    generator = AppleVisionGenerator(spec, timeout_s=0.0001)  # no reading finishes this fast
    with pytest.raises(LLMError, match="timed out"):
        generator.generate("x", images=[picture_with_text("SLOW 1")])
    generator.timeout_s = 30
    assert "4821" in json.loads(generator.generate("x", images=[picture_with_text("GATE CODE 4821")]))["text"]
