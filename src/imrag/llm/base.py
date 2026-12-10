"""The thin model abstraction: pipeline code talks to these two interfaces only.

An `Embedder` turns text into unit-length vectors; a `Generator` turns a
prompt into text (optionally JSON matching a schema). Which backend sits
behind them (Ollama today, a deterministic fake in tests) is decided by
config, in imrag/llm/registry.py.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from imrag.config import ModelSpec

Vectors = NDArray[np.float32]


class LLMError(Exception):
    """A model call failed. Messages never include prompt or message text."""


class HostUnavailable(LLMError):
    """The model host is offline, asleep or timing out. Safe to retry later."""


class ModelMissing(LLMError):
    """The host is up but does not have the requested model."""


class PrivacyGuardError(LLMError):
    """A host or model would send data off the local network. Never retried."""


class Embedder(Protocol):
    spec: ModelSpec

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        """(n, dim) float32, each row L2-normalized."""
        ...

    def embed_query(self, text: str) -> Vectors:
        """(dim,) float32, L2-normalized."""
        ...

    def fingerprint(self) -> str:
        """Identifies the exact weights (e.g. a digest), so an index can detect a changed model."""
        ...


class Generator(Protocol):
    spec: ModelSpec

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        schema: dict[str, Any] | None = None,
        images: Sequence[bytes] | None = None,
    ) -> str:
        """Return the model's reply. With `schema`, the reply is JSON matching it.

        `images` are raw image files (JPEG or PNG) shown to the model with the
        prompt; only vision models accept them.
        """
        ...


class Scorer(Protocol):
    """Rates how well each passage answers a question, as a probability in [0, 1]."""

    spec: ModelSpec

    def score(self, question: str, passages: Sequence[str]) -> list[float]:
        ...


def normalize(vectors: NDArray[Any]) -> Vectors:
    """L2-normalize rows so that a dot product is cosine similarity."""
    array = np.asarray(vectors, dtype=np.float32)
    if array.ndim == 1:
        norm = float(np.linalg.norm(array))
        return np.asarray(array / norm if norm > 0 else array, dtype=np.float32)
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return np.asarray(array / norms, dtype=np.float32)


def parse_json(text: str) -> dict[str, Any]:
    """Parse a JSON object from a model reply, tolerating stray text around it."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise LLMError("model reply was not JSON") from None
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            raise LLMError("model reply was not JSON") from None
    if not isinstance(value, dict):
        raise LLMError("model reply was not a JSON object")
    return value


def generate_json(
    generator: Generator,
    prompt: str,
    schema: dict[str, Any],
    *,
    system: str | None = None,
    images: Sequence[bytes] | None = None,
) -> dict[str, Any]:
    return parse_json(generator.generate(prompt, system=system, schema=schema, images=images))
