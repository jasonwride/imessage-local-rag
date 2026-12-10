"""Ollama backend — and the only module in the project that opens a network connection.

Two privacy guards live here, because this is where data could leave:

1. `assert_local_url`: the host must be loopback or a private-LAN address.
2. `OllamaClient.assert_local_model`: Ollama can proxy "cloud" models that run
   on someone else's servers. Those are refused, by name and by asking the
   host whether the model is remote.

Errors raised from here carry a status and Ollama's own short error string,
never the prompt.
"""

from __future__ import annotations

import base64
import ipaddress
import re
import socket
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

import httpx
import numpy as np

from imrag.config import ModelSpec
from imrag.llm.base import (
    HostUnavailable,
    LLMError,
    ModelMissing,
    PrivacyGuardError,
    Vectors,
    normalize,
)

MAX_EMBED_CHARS = 8000  # longer inputs are cut before sending; embedding models truncate anyway
_MIN_EMBED_CHARS = 200  # stop shortening here and report the error
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)
_UNAVAILABLE = (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError)


# Spelled out rather than using ipaddress.is_private, which also accepts ranges
# (documentation, benchmarking, reserved) that are not a home network.
_LOCAL_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8", "::1/128",  # this machine
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # private IPv4 (RFC 1918)
        "169.254.0.0/16", "fe80::/10",  # link-local
        "fc00::/7",  # private IPv6
    )
)


def _is_local_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return any(ip.version == network.version and ip in network for network in _LOCAL_NETWORKS)


def assert_local_url(url: str) -> None:
    """Refuse any model host that is not on this machine or the private LAN."""
    host = urlparse(url).hostname
    if not host:
        raise PrivacyGuardError(f"model host URL {url!r} has no hostname")
    if host == "localhost":
        return
    try:
        addresses = [host] if _looks_like_ip(host) else sorted(
            {str(info[4][0]) for info in socket.getaddrinfo(host, None)}
        )
    except socket.gaierror as exc:
        raise HostUnavailable(f"cannot resolve model host {host!r}") from exc
    for address in addresses:
        if not _is_local_address(address.split("%")[0]):
            raise PrivacyGuardError(
                f"model host {host!r} resolves to {address}, which is not a loopback or private-LAN "
                "address. This app only talks to local model hosts."
            )


def _looks_like_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _is_too_long(exc: LLMError) -> bool:
    """True for Ollama's "input length exceeds the context length" rejection (HTTP 413 or 400)."""
    message = str(exc).lower()
    return "context length" in message or "http 413" in message


class OllamaClient:
    """Minimal client for the Ollama HTTP API (one per host)."""

    def __init__(
        self,
        base_url: str,
        *,
        connect_timeout: float = 5,
        request_timeout: float = 600,
        keep_alive: str = "10m",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        assert_local_url(base_url)
        self.base_url = base_url.rstrip("/")
        self.keep_alive = keep_alive
        self._timeout = httpx.Timeout(request_timeout, connect=connect_timeout)
        self._transport = transport
        self._http = self._new_client()
        self._local_models: set[str] = set()

    def _new_client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, timeout=self._timeout, transport=self._transport)

    def close(self) -> None:
        self._http.close()

    # -- plumbing -------------------------------------------------------------
    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None,
                 *, timeout: float | None = None) -> dict[str, Any]:
        try:
            response = self._http.request(
                method, path, json=payload, timeout=timeout if timeout else httpx.USE_CLIENT_DEFAULT
            )
        except _UNAVAILABLE as exc:
            # Drop pooled connections: after the host drops off (sleep, Wi-Fi), a reused
            # keep-alive socket can be dead and hang until the read timeout. Start fresh.
            self._http.close()
            self._http = self._new_client()
            raise HostUnavailable(f"Ollama host {self.base_url} is not reachable ({type(exc).__name__})") from None
        if response.status_code >= 400:
            try:
                detail = str(response.json().get("error", ""))[:200]
            except ValueError:
                detail = ""
            if response.status_code == 404 or "not found" in detail:
                raise ModelMissing(f"{self.base_url}: {detail or 'model not found'}")
            if response.status_code in (502, 503, 504):
                raise HostUnavailable(f"Ollama host {self.base_url} returned HTTP {response.status_code}")
            raise LLMError(f"Ollama HTTP {response.status_code}: {detail}")
        data = response.json()
        if not isinstance(data, dict):
            raise LLMError("unexpected reply from Ollama")
        return data

    # -- host information -----------------------------------------------------
    def version(self) -> str:
        """Cheap health check; raises HostUnavailable when the host is down or asleep."""
        return str(self._request("GET", "/api/version", timeout=5).get("version", ""))

    def is_up(self) -> bool:
        try:
            self.version()
        except LLMError:
            return False
        return True

    def list_models(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/api/tags", timeout=15).get("models", []))

    def show(self, model: str) -> dict[str, Any]:
        return self._request("POST", "/api/show", {"model": model}, timeout=30)

    def capabilities(self, model: str) -> list[str]:
        """What the model can do, as Ollama reports it (e.g. "completion", "vision", "audio")."""
        return [str(c) for c in self.show(model).get("capabilities") or []]

    def digest(self, model: str) -> str:
        """Digest of the installed weights for `model` ("" if the host does not list it)."""
        wanted = {model, f"{model}:latest"} if ":" not in model else {model}
        for entry in self.list_models():
            if entry.get("name") in wanted or entry.get("model") in wanted:
                return str(entry.get("digest", ""))[:16]
        return ""

    def assert_local_model(self, model: str) -> None:
        """Refuse models that Ollama would run on a remote server."""
        if model in self._local_models:
            return
        lowered = model.lower()
        if lowered.endswith("-cloud") or lowered.endswith(":cloud"):
            raise PrivacyGuardError(f"model {model!r} is an Ollama cloud model; only local models are allowed")
        info = self.show(model)
        if info.get("remote_host") or info.get("remote_model"):
            raise PrivacyGuardError(f"model {model!r} runs on a remote host; only local models are allowed")
        self._local_models.add(model)

    # -- inference ------------------------------------------------------------
    def embed(self, model: str, inputs: Sequence[str], options: dict[str, Any] | None = None) -> list[list[float]]:
        self.assert_local_model(model)
        data = self._request("POST", "/api/embed", {
            "model": model, "input": list(inputs), "truncate": True,
            "options": options or {}, "keep_alive": self.keep_alive,
        })
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(inputs):
            raise LLMError("Ollama returned the wrong number of embeddings")
        return embeddings

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        options: dict[str, Any] | None = None,
        schema: dict[str, Any] | None = None,
        think: bool | None = None,
    ) -> str:
        self.assert_local_model(model)
        payload: dict[str, Any] = {
            "model": model, "messages": messages, "stream": False,
            "options": options or {}, "keep_alive": self.keep_alive,
        }
        if schema is not None:
            payload["format"] = schema
        if think is not None:
            payload["think"] = think
        try:
            data = self._request("POST", "/api/chat", payload)
        except LLMError as exc:
            # Models without a thinking mode reject the `think` flag: retry once without it.
            if think is None or "think" not in str(exc).lower():
                raise
            payload.pop("think")
            data = self._request("POST", "/api/chat", payload)
        content = str(data.get("message", {}).get("content", ""))
        return _THINK_BLOCK.sub("", content).strip()


    def decide(self, model: str, state: str, instructions: str) -> float:
        """Ask a "decision" model a yes/no question about `state`; returns P(yes).

        Decision models (Ollama 0.40.9+) do not generate text: they return a
        probability for a question about the text they are given.
        """
        self.assert_local_model(model)
        data = self._request("POST", "/v1/systemone", {
            "model": model,
            "state": state,
            "questions": {"relevant": {"type": "noul", "instructions": instructions}},
        })
        try:
            return float(data["answers"]["relevant"]["noul"])
        except (KeyError, TypeError, ValueError):
            raise LLMError("unexpected reply from the decision endpoint") from None


class OllamaScorer:
    """Pointwise relevance scoring with a decision model: one small call per passage."""

    INSTRUCTIONS = (
        "The text is an excerpt from a personal text message history. Does it contain the "
        "information needed to answer this question? Question: {question}"
    )
    MAX_PASSAGE_CHARS = 3000

    def __init__(self, spec: ModelSpec, client: OllamaClient) -> None:
        self.spec = spec
        self.client = client

    def score(self, question: str, passages: Sequence[str]) -> list[float]:
        instructions = self.INSTRUCTIONS.format(question=question)
        return [
            self.client.decide(self.spec.name, passage[: self.MAX_PASSAGE_CHARS], instructions)
            for passage in passages
        ]


class OllamaEmbedder:
    def __init__(self, spec: ModelSpec, client: OllamaClient) -> None:
        self.spec = spec
        self.client = client

    def _embed(self, texts: Sequence[str], prefix: str) -> Vectors:
        out: list[list[float]] = []
        for start in range(0, len(texts), self.spec.batch_size):
            batch = [prefix + text[:MAX_EMBED_CHARS] for text in texts[start : start + self.spec.batch_size]]
            try:
                out.extend(self.client.embed(self.spec.name, batch, self.spec.options))
            except LLMError as exc:
                if not _is_too_long(exc):
                    raise
                out.extend(self._embed_shortening(text) for text in batch)
        return normalize(np.asarray(out, dtype=np.float32))

    def _embed_shortening(self, text: str) -> list[float]:
        """Embed one text, halving it until the model accepts it.

        Some models reject an over-long input outright instead of truncating
        it, and how many tokens a text becomes is not knowable from here.
        The start of a window carries its header and first messages, so that
        is the part kept.
        """
        while True:
            try:
                return self.client.embed(self.spec.name, [text], self.spec.options)[0]
            except LLMError as exc:
                if not _is_too_long(exc) or len(text) <= _MIN_EMBED_CHARS:
                    raise
                text = text[: len(text) // 2]

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        return self._embed(texts, self.spec.document_prefix)

    def embed_query(self, text: str) -> Vectors:
        return np.asarray(self._embed([text], self.spec.query_prefix)[0], dtype=np.float32)

    def fingerprint(self) -> str:
        return self.client.digest(self.spec.name)


class OllamaGenerator:
    def __init__(self, spec: ModelSpec, client: OllamaClient) -> None:
        self.spec = spec
        self.client = client

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        schema: dict[str, Any] | None = None,
        images: Sequence[bytes] | None = None,
    ) -> str:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
        user: dict[str, Any] = {"role": "user", "content": prompt}
        if images:
            # Ollama takes images as base64 in the same chat request, to the same guarded host.
            user["images"] = [base64.b64encode(image).decode("ascii") for image in images]
        messages.append(user)
        return self.client.chat(
            self.spec.name, messages, options=self.spec.options, schema=schema, think=self.spec.think
        )
