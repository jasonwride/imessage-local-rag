"""Model access. Pipeline code imports from here and never names a backend."""

from imrag.llm.base import (
    Embedder,
    Generator,
    HostUnavailable,
    LLMError,
    ModelMissing,
    PrivacyGuardError,
    Scorer,
    generate_json,
    parse_json,
)
from imrag.llm.registry import make_embedder, make_generator, make_scorer

__all__ = [
    "Embedder", "Generator", "HostUnavailable", "LLMError", "ModelMissing", "PrivacyGuardError",
    "Scorer", "generate_json", "make_embedder", "make_generator", "make_scorer", "parse_json",
]
