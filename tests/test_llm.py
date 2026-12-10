"""Model layer: config resolution, the Ollama client, and the local-only privacy guards.

No real network: the Ollama HTTP API is simulated with httpx.MockTransport.
"""

from __future__ import annotations

import base64
import json
import socket
from typing import Any

import httpx
import numpy as np
import pytest

from imrag.config import REPO_ROOT, ConfigError, ModelSpec, load_config
from imrag.llm import HostUnavailable, LLMError, ModelMissing, PrivacyGuardError, parse_json
from imrag.llm.fake import FakeEmbedder, FakeGenerator
from imrag.llm.ollama import (
    OllamaClient,
    OllamaEmbedder,
    OllamaGenerator,
    OllamaScorer,
    assert_local_url,
)


# --- config -----------------------------------------------------------------------
def test_model_roles_resolve_host_and_prefixes() -> None:
    cfg = load_config(REPO_ROOT, {
        "hosts": {"pc": "http://192.168.1.50:11434/"},
        "models": {"embedding": {"host": "pc", "name": "nomic-embed-text:v1.5"}},
    }, use_local=False)
    spec = cfg.model("embedding")
    assert spec.host_url == "http://192.168.1.50:11434"
    assert spec.query_prefix == "search_query: "  # profile found by the name without its tag
    assert spec.document_prefix == "search_document: "
    assert spec.slug == "nomic-embed-text-v1.5"
    assert cfg.model("answer").think is False


def test_unset_host_gives_a_fix_it_message() -> None:
    cfg = load_config(REPO_ROOT, {"hosts": {"pc": ""}, "models": {"answer": {"host": "pc"}}}, use_local=False)
    with pytest.raises(ConfigError, match="config.local.toml"):
        cfg.model("answer")
    with pytest.raises(ConfigError, match="unknown model role"):
        cfg.model("nonsense")


def test_swapping_a_model_is_one_override() -> None:
    cfg = load_config(REPO_ROOT, use_local=False)
    swapped = cfg.with_overrides({"models": {"embedding": {"name": "something-else"}}})
    assert swapped.model("embedding").name == "something-else"
    assert swapped.model("embedding").host_url == cfg.model("embedding").host_url
    assert cfg.model("embedding").name != "something-else"  # the original is untouched


# --- local-only guard -------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434", "http://localhost:11434", "http://10.0.0.50:11434",
    "http://192.168.1.20:11434", "http://172.16.4.4:11434", "http://[::1]:11434",
    "http://169.254.10.10:11434",
])
def test_local_and_lan_hosts_are_allowed(url: str) -> None:
    assert_local_url(url)


@pytest.mark.parametrize("url", ["http://8.8.8.8:11434", "https://1.1.1.1", "http://100.64.0.1:11434"])
def test_public_addresses_are_refused(url: str) -> None:
    with pytest.raises(PrivacyGuardError):
        assert_local_url(url)


def test_hostnames_are_resolved_before_being_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_resolve(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        address = {"gpu-box.local": "10.0.0.50", "api.example.com": "203.0.113.9"}[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_resolve)
    assert_local_url("http://gpu-box.local:11434")
    with pytest.raises(PrivacyGuardError, match="not a loopback or private-LAN"):
        assert_local_url("https://api.example.com")
    with pytest.raises(PrivacyGuardError):
        OllamaClient("https://api.example.com")  # refused before any request is made


# --- Ollama client ------------------------------------------------------------------
class FakeOllama:
    """A tiny in-memory Ollama: records requests and answers like the real API."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.remote_models: set[str] = set()
        self.reject_think = False
        self.fail_with: Exception | None = None
        self.status: int | None = None
        self.max_input_chars = 0  # >0: reject longer embedding inputs, as some models do

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.url.path, body))
        if self.fail_with is not None:
            raise self.fail_with
        if self.status is not None:
            return httpx.Response(self.status, json={"error": "boom"})
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.35.0"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "bge-m3:latest", "digest": "abcdef0123456789ffff", "size": 1_200_000_000},
            ]})
        if path == "/api/show":
            if body["model"] == "missing-model":
                return httpx.Response(404, json={"error": "model 'missing-model' not found"})
            extra = {"remote_host": "https://ollama.com"} if body["model"] in self.remote_models else {}
            capabilities = ["completion", "vision"] if body["model"].startswith("qwen") else ["completion"]
            return httpx.Response(200, json={"details": {}, "capabilities": capabilities, **extra})
        if path == "/api/embed":
            if self.max_input_chars and any(len(text) > self.max_input_chars for text in body["input"]):
                return httpx.Response(413, json={"error": "the input length exceeds the context length"})
            return httpx.Response(200, json={"embeddings": [[3.0, 4.0] for _ in body["input"]]})
        if path == "/v1/systemone":
            if body["model"] == "broken-decider":
                return httpx.Response(200, json={"answers": {}})
            probability = 0.9 if "dinner" in body["state"] else 0.1
            return httpx.Response(200, json={"answers": {"relevant": {"type": "noul", "noul": probability}}})
        if path == "/api/chat":
            if self.reject_think and "think" in body:
                return httpx.Response(400, json={"error": "model does not support thinking (think)"})
            return httpx.Response(200, json={"message": {"content": "<think>hmm</think>  hello "}})
        return httpx.Response(404, json={"error": "unknown path"})


def make_client(server: FakeOllama) -> OllamaClient:
    return OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(server))


def spec(role: str = "embedding", **overrides: Any) -> ModelSpec:
    base: dict[str, Any] = dict(role=role, backend="ollama", name="bge-m3", host_key="mac",
                                host_url="http://127.0.0.1:11434")
    return ModelSpec(**{**base, **overrides})


def test_embedder_prefixes_batches_and_normalizes() -> None:
    server = FakeOllama()
    embedder = OllamaEmbedder(spec(batch_size=2, document_prefix="doc: ", query_prefix="q: "), make_client(server))
    vectors = embedder.embed_documents(["a", "b", "c"])
    assert vectors.shape == (3, 2)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)
    embeds = [body for path, body in server.requests if path == "/api/embed"]
    assert [body["input"] for body in embeds] == [["doc: a", "doc: b"], ["doc: c"]]
    assert np.allclose(embedder.embed_query("x"), [0.6, 0.8])
    assert server.requests[-1][1]["input"] == ["q: x"]
    assert embedder.fingerprint() == "abcdef0123456789"  # digest of the installed weights
    # The cloud check ran once for the model, not once per call.
    assert sum(1 for path, _ in server.requests if path == "/api/show") == 1


def test_over_long_inputs_are_shortened_instead_of_failing() -> None:
    server = FakeOllama()
    server.max_input_chars = 1000
    embedder = OllamaEmbedder(spec(batch_size=4), make_client(server))
    texts = ["short one", "y" * 3500, "another short one"]
    vectors = embedder.embed_documents(texts)
    assert vectors.shape == (3, 2)  # every text still gets a vector, in order
    sent = [body["input"] for path, body in server.requests if path == "/api/embed"]
    assert sent[0] == texts  # first the whole batch...
    assert [len(batch) for batch in sent[1:]] == [1, 1, 1, 1, 1]  # ...then one at a time
    assert [len(batch[0]) for batch in sent[2:5]] == [3500, 1750, 875]  # the long one halved until accepted

    server.max_input_chars = 50  # nothing reasonable fits: the error is reported, not looped on
    with pytest.raises(LLMError, match="context length"):
        embedder.embed_documents(["z" * 3000])


def test_generator_sends_schema_and_strips_thinking() -> None:
    server = FakeOllama()
    generator = OllamaGenerator(spec("answer", name="qwen3.5:9b", think=False, options={"temperature": 0.1}),
                                make_client(server))
    schema = {"type": "object"}
    assert generator.generate("question", system="be brief", schema=schema) == "hello"
    path, body = server.requests[-1]
    assert path == "/api/chat"
    assert body["format"] == schema and body["think"] is False and body["stream"] is False
    assert body["options"] == {"temperature": 0.1}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_generator_sends_images_base64_in_the_same_local_request() -> None:
    server = FakeOllama()
    client = make_client(server)
    generator = OllamaGenerator(spec("captioner", name="qwen3.5:9b"), client)
    picture = b"\xff\xd8\xff\xe0 not really a jpeg"
    assert generator.generate("describe", schema={"type": "object"}, images=[picture]) == "hello"
    path, body = server.requests[-1]
    assert path == "/api/chat"
    user = body["messages"][-1]
    assert user["role"] == "user" and user["content"] == "describe"
    assert [base64.b64decode(image) for image in user["images"]] == [picture]
    # Without images, the request has no images key at all.
    generator.generate("plain")
    assert "images" not in server.requests[-1][1]["messages"][-1]
    assert "vision" in client.capabilities("qwen3.5:9b")
    assert "vision" not in client.capabilities("bge-m3")


def test_fake_generator_captions_images_with_a_script() -> None:
    from imrag.llm.base import generate_json

    fake = FakeGenerator(spec("captioner", backend="fake"), lambda *_: "text reply")
    reply = generate_json(fake, "describe", {"type": "object"}, images=[b"abc"])
    assert reply["description"].startswith("a picture with fingerprint ")
    assert fake.images == [[b"abc"]]
    assert fake.generate("no images") == "text reply"

    scripted = FakeGenerator(
        spec("captioner", backend="fake"),
        image_responder=lambda prompt, images, schema: json.dumps({"description": f"{len(images)} image(s)", "text": ""}),
    )
    assert generate_json(scripted, "describe", {"type": "object"}, images=[b"a", b"b"])["description"] == "2 image(s)"


def test_models_without_thinking_support_are_retried_without_the_flag() -> None:
    server = FakeOllama()
    server.reject_think = True
    generator = OllamaGenerator(spec("answer", think=False), make_client(server))
    assert generator.generate("hi") == "hello"
    chats = [body for path, body in server.requests if path == "/api/chat"]
    assert "think" in chats[0] and "think" not in chats[1]


def test_decision_model_scores_each_passage() -> None:
    server = FakeOllama()
    scorer = OllamaScorer(spec("reranker", name="d3:4b"), make_client(server))
    scores = scorer.score("Where is dinner?", ["dinner at Luigi's at 7", "the car needs a new alternator", "x" * 9000])
    assert scores == [0.9, 0.1, 0.1]
    calls = [body for path, body in server.requests if path == "/v1/systemone"]
    assert len(calls) == 3 and all(call["model"] == "d3:4b" for call in calls)
    question = calls[0]["questions"]["relevant"]
    assert question["type"] == "noul" and "Where is dinner?" in question["instructions"]
    assert len(calls[2]["state"]) == OllamaScorer.MAX_PASSAGE_CHARS  # long passages are cut

    with pytest.raises(LLMError, match="decision endpoint"):
        OllamaScorer(spec("reranker", name="broken-decider"), make_client(server)).score("q", ["text"])


def test_cloud_models_are_refused() -> None:
    server = FakeOllama()
    server.remote_models.add("big-model")
    client = make_client(server)
    with pytest.raises(PrivacyGuardError, match="cloud model"):
        client.chat("qwen3-coder:480b-cloud", [{"role": "user", "content": "hi"}])
    with pytest.raises(PrivacyGuardError, match="remote host"):
        client.embed("big-model", ["secret"])
    # Nothing was sent to an inference endpoint in either case.
    assert not [path for path, _ in server.requests if path in ("/api/chat", "/api/embed")]


def test_errors_are_classified_and_do_not_leak_prompts() -> None:
    server = FakeOllama()
    client = make_client(server)
    with pytest.raises(ModelMissing):
        client.embed("missing-model", ["hello"])

    server.fail_with = httpx.ConnectError("connection refused")
    with pytest.raises(HostUnavailable) as offline:
        client.version()
    assert not client.is_up()

    server.fail_with = httpx.ReadTimeout("timed out")
    with pytest.raises(HostUnavailable):
        client.list_models()

    server.fail_with, server.status = None, 503
    with pytest.raises(HostUnavailable):
        client.list_models()
    server.status = 500
    with pytest.raises(LLMError) as failure:
        client._request("POST", "/api/chat", {"messages": [{"content": "my private message"}]})
    assert "my private message" not in str(failure.value) and "my private message" not in str(offline.value)


# --- helpers ------------------------------------------------------------------------
def test_parse_json_tolerates_wrapping_text() -> None:
    assert parse_json('{"a": 1}') == {"a": 1}
    assert parse_json('Sure! ```json\n{"a": {"b": 2}}\n```') == {"a": {"b": 2}}
    for bad in ("no json here", "[1, 2]", "{broken"):
        with pytest.raises(LLMError):
            parse_json(bad)


def test_fake_embedder_is_deterministic_and_lexical() -> None:
    embedder = FakeEmbedder(spec(backend="fake"))
    a, b, c = embedder.embed_documents(["dinner at seven", "dinner at eight", "car repair quote"])
    assert np.allclose(embedder.embed_documents(["dinner at seven"])[0], a)
    assert float(a @ b) > float(a @ c)
    assert np.isclose(float(np.linalg.norm(embedder.embed_query("dinner"))), 1.0)


def test_a_network_failure_drops_pooled_connections() -> None:
    """After the host drops off, the next request must not reuse a possibly dead connection."""
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("stale connection", request=request)
        return httpx.Response(200, json={"version": "0.40.16"})

    client = OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(flaky))
    first = client._http
    assert not client.is_up()
    assert client._http is not first and first.is_closed
    assert client.is_up() and client.version() == "0.40.16"
