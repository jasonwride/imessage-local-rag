"""Apple Vision as a caption "model": macOS's own text reader and image labeller.

It runs inside this process on the Mac (no download, no network) and answers
the caption prompt the way a vision model would, as JSON with "description"
and "text", so the caption queue, its cache and `captions check` work
unchanged (`--set models.captioner.backend=apple`). The prompt is ignored:

- "text" is every line Apple's OCR reads with at least `MIN_TEXT_CONFIDENCE`,
  in reading order;
- "description" lists Apple's most confident labels for the picture
  ("outdoor, dog, grass"), plus how many faces it found. It names no one.

It is literal and rarely invents text, but cannot say what is going on; that
is why it is both a captioner of its own and the reference the vision models
are scored against (DECISIONS.md, media).

Apple's text recognizer can hang inside macOS on some pictures (seen once in
6,300 real photos, 2026-12-08), so the reading happens in a small helper
process (`python -m imrag.llm.apple`) that gets `TIMEOUT_S` per picture and is
restarted when it runs over.
"""

from __future__ import annotations

import json
import select
import subprocess
import sys
from collections.abc import Sequence
from typing import Any

from imrag.config import ModelSpec
from imrag.llm.base import LLMError

MIN_TEXT_CONFIDENCE = 0.3
MIN_LABEL_CONFIDENCE = 0.3
MAX_LABELS = 5
TIMEOUT_S = 30.0


def read_image(data: bytes) -> dict[str, Any]:
    """OCR lines (text, confidence), labels (name, confidence) and a face count for one image."""
    try:
        import Foundation
        import Vision
    except ImportError as exc:  # not on macOS, or pyobjc missing
        raise LLMError("Apple Vision needs macOS and pyobjc-framework-Vision") from exc

    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
        Foundation.NSData.dataWithBytes_length_(data, len(data)), None
    )
    text = Vision.VNRecognizeTextRequest.alloc().init()
    text.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    text.setUsesLanguageCorrection_(True)
    labels = Vision.VNClassifyImageRequest.alloc().init()
    faces = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    ok, error = handler.performRequests_error_([text, labels, faces], None)
    if not ok:
        raise LLMError(f"Apple Vision could not read the image ({type(error).__name__})")
    lines = []
    for observation in text.results() or []:
        best = observation.topCandidates_(1)
        if best:
            lines.append((str(best[0].string()), float(best[0].confidence())))
    found = sorted(
        ((str(o.identifier()), float(o.confidence())) for o in labels.results() or []),
        key=lambda pair: -pair[1],
    )
    return {"lines": lines, "labels": found, "faces": len(faces.results() or [])}


def as_caption(reading: dict[str, Any]) -> dict[str, str]:
    """Apple's reading -> the caption JSON the queue expects."""
    labels = [name.replace("_", " ") for name, conf in reading["labels"][:MAX_LABELS]
              if conf >= MIN_LABEL_CONFIDENCE]
    faces = reading["faces"]
    if faces:
        labels.append("1 face" if faces == 1 else f"{faces} faces")
    text = " ".join(line for line, conf in reading["lines"] if conf >= MIN_TEXT_CONFIDENCE)
    return {"description": ", ".join(labels), "text": text}


class AppleVisionGenerator:
    """Answers caption requests with Apple Vision in a helper process; refuses anything without an image."""

    def __init__(self, spec: ModelSpec, timeout_s: float = TIMEOUT_S) -> None:
        self.spec = spec
        self.timeout_s = timeout_s
        self._worker: subprocess.Popen[bytes] | None = None

    def _stop(self) -> None:
        if self._worker is not None:
            self._worker.kill()
            self._worker.wait()
            self._worker = None

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        schema: dict[str, Any] | None = None,
        images: Sequence[bytes] | None = None,
    ) -> str:
        if not images:
            raise LLMError("the apple backend only reads images")
        if self._worker is None or self._worker.poll() is not None:
            self._worker = subprocess.Popen(
                [sys.executable, "-m", "imrag.llm.apple"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        worker = self._worker
        assert worker.stdin is not None and worker.stdout is not None
        try:
            worker.stdin.write(len(images[0]).to_bytes(4, "big") + images[0])
            worker.stdin.flush()
        except OSError as exc:
            self._stop()
            raise LLMError("the Apple Vision helper stopped") from exc
        ready, _, _ = select.select([worker.stdout], [], [], self.timeout_s)
        line = worker.stdout.readline() if ready else b""
        if not line:
            self._stop()  # hung or crashed: the next picture gets a fresh helper
            raise LLMError("Apple Vision timed out or stopped on this image")
        reply = json.loads(line)
        if "error" in reply:
            raise LLMError(f"Apple Vision could not read the image ({reply['error']})")
        return json.dumps(reply["caption"])


def _serve() -> None:
    """Helper process: read length-prefixed images on stdin, write one JSON line per image."""
    stdin, stdout = sys.stdin.buffer, sys.stdout
    while True:
        header = stdin.read(4)
        if len(header) < 4:
            return  # the caller closed the pipe or exited
        data = stdin.read(int.from_bytes(header, "big"))
        try:
            out: dict[str, Any] = {"caption": as_caption(read_image(data))}
        except Exception as exc:  # report the class only; never message content
            out = {"error": type(exc).__name__}
        stdout.write(json.dumps(out) + "\n")
        stdout.flush()


if __name__ == "__main__":
    _serve()
