"""Build the Embedder / Generator for a model role from config.

This is the one place that maps `backend = "..."` to a class. Adding another
backend means adding a branch here and nothing in the pipeline changes.
"""

from __future__ import annotations

from dataclasses import replace

from imrag.config import Config, ConfigError, ModelSpec
from imrag.llm.apple import AppleVisionGenerator
from imrag.llm.base import Embedder, Generator, Scorer
from imrag.llm.fake import FakeEmbedder, FakeGenerator, FakeScorer
from imrag.llm.ollama import OllamaClient, OllamaEmbedder, OllamaGenerator, OllamaScorer

_clients: dict[str, OllamaClient] = {}


def ollama_client(cfg: Config, host_url: str) -> OllamaClient:
    """One shared client per host URL."""
    if host_url not in _clients:
        settings = cfg.section("ollama")
        _clients[host_url] = OllamaClient(
            host_url,
            connect_timeout=float(settings.get("connect_timeout_s", 5)),
            request_timeout=float(settings.get("request_timeout_s", 600)),
            keep_alive=str(settings.get("keep_alive", "10m")),
        )
    return _clients[host_url]


def make_embedder(cfg: Config, spec: ModelSpec | None = None) -> Embedder:
    spec = spec or cfg.model("embedding")
    if spec.backend == "fake":
        return FakeEmbedder(spec)
    if spec.backend == "ollama":
        return OllamaEmbedder(spec, ollama_client(cfg, spec.host_url))
    raise ConfigError(f"[models.{spec.role}].backend = {spec.backend!r}; expected 'ollama' or 'fake'")


def make_generator(cfg: Config, role: str, name: str | None = None) -> Generator:
    """The model for `role`; `name` swaps in another model on the same host (the jury uses this)."""
    spec = cfg.model(role)
    if name:
        spec = replace(spec, name=name)
    if spec.backend == "fake":
        return FakeGenerator(spec)
    if spec.backend == "ollama":
        return OllamaGenerator(spec, ollama_client(cfg, spec.host_url))
    if spec.backend == "apple":  # Apple Vision on this Mac; reads images only (captions)
        return AppleVisionGenerator(spec)
    raise ConfigError(f"[models.{role}].backend = {spec.backend!r}; expected 'ollama', 'apple' or 'fake'")


def make_scorer(cfg: Config, role: str = "reranker") -> Scorer:
    spec = cfg.model(role)
    if spec.backend == "fake":
        return FakeScorer(spec)
    if spec.backend == "ollama":
        return OllamaScorer(spec, ollama_client(cfg, spec.host_url))
    raise ConfigError(f"[models.{role}].backend = {spec.backend!r}; expected 'ollama' or 'fake'")
