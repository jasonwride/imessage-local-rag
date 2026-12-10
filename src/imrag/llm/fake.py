"""Deterministic, offline stand-ins for real models.

`FakeEmbedder` hashes words into a fixed-size vector (a bag of words), so
texts that share words are similar. It is nothing like a real embedding
model, but it is stable, instant and good enough to test the plumbing.

`FakeGenerator` answers with whatever its `responder` function returns, so a
test can script the "model". A call with images goes to `image_responder`
instead, which by default "captions" each picture with its file fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from imrag.config import ModelSpec
from imrag.llm.base import Vectors, normalize

_WORD = re.compile(r"[a-z0-9]+")
Responder = Callable[[str, str | None, dict[str, Any] | None], str]
ImageResponder = Callable[[str, list[bytes], dict[str, Any] | None], str]


class FakeEmbedder:
    def __init__(self, spec: ModelSpec, dim: int = 256) -> None:
        self.spec = spec
        self.dim = dim
        self.calls = 0  # number of texts embedded; tests use this to check caching

    def _vector(self, text: str) -> np.ndarray[Any, np.dtype[np.float32]]:
        vector = np.zeros(self.dim, dtype=np.float32)
        for word in _WORD.findall(text.lower()):
            digest = hashlib.md5(word.encode()).digest()
            index = int.from_bytes(digest[:4], "little") % self.dim
            vector[index] += 1.0 if digest[4] % 2 else -1.0
        return vector

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        self.calls += len(texts)
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return normalize(np.stack([self._vector(self.spec.document_prefix + t) for t in texts]))

    def embed_query(self, text: str) -> Vectors:
        return normalize(self._vector(self.spec.query_prefix + text))

    def fingerprint(self) -> str:
        return f"fake-{self.dim}"


class FakeScorer:
    """Scores a passage by the share of the question's words it contains."""

    def __init__(self, spec: ModelSpec) -> None:
        self.spec = spec
        self.calls = 0

    def score(self, question: str, passages: Sequence[str]) -> list[float]:
        self.calls += len(passages)
        wanted = set(_WORD.findall(question.lower()))
        return [
            len(wanted & set(_WORD.findall(passage.lower()))) / len(wanted) if wanted else 0.0
            for passage in passages
        ]


def _empty_reply(prompt: str, system: str | None, schema: dict[str, Any] | None) -> str:
    return "{}" if schema is not None else ""


def _fingerprint_caption(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
    """A stable, obviously fake caption: which picture this was, by content hash."""
    names = ", ".join(hashlib.sha256(image).hexdigest()[:8] for image in images)
    description = f"a picture with fingerprint {names}"
    return json.dumps({"description": description, "text": ""}) if schema is not None else description


class FakeGenerator:
    def __init__(
        self,
        spec: ModelSpec,
        responder: Responder | None = None,
        image_responder: ImageResponder | None = None,
    ) -> None:
        self.spec = spec
        self.responder = responder or _empty_reply
        self.image_responder = image_responder or _fingerprint_caption
        self.prompts: list[str] = []
        self.images: list[list[bytes]] = []  # images sent with each call that had any

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        schema: dict[str, Any] | None = None,
        images: Sequence[bytes] | None = None,
    ) -> str:
        self.prompts.append(prompt)
        if images:
            self.images.append(list(images))
            return self.image_responder(prompt, list(images), schema)
        return self.responder(prompt, system, schema)
