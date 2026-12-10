"""Index tests: versioning by chunker + embedding model, incremental and resumable builds."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from imrag.config import Config
from imrag.fixture import build_fixture
from imrag.index import Filter, IndexMismatch, build_index, open_index
from imrag.index.store import IndexStore, fts_query
from imrag.ingest.pipeline import run_ingest
from imrag.llm import HostUnavailable
from imrag.llm.base import Vectors
from imrag.llm.fake import FakeEmbedder
from tests.conftest import make_config


def index_files(cfg: Config) -> list[str]:
    return sorted(p.name for p in cfg.paths.index_dir.glob("*.db"))


class FlakyEmbedder(FakeEmbedder):
    """Fails with HostUnavailable after a number of batches, like a PC going to sleep."""

    def __init__(self, cfg: Config, fail_after_batches: int) -> None:
        super().__init__(cfg.model("embedding"))
        self.remaining = fail_after_batches

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        if self.remaining <= 0:
            raise HostUnavailable("asleep")
        self.remaining -= 1
        return super().embed_documents(texts)


def test_build_embeds_each_distinct_text_once_and_is_idempotent(cfg: Config) -> None:
    first = build_index(cfg)
    assert first["chunks"] > 100
    assert first["vectors"] == first["embedded"] <= first["chunks"]  # identical chunk texts share a vector
    assert first["pending_embeddings"] == 0
    assert first["dim"] == 256

    second = build_index(cfg)
    assert second["embedded"] == 0
    assert second["chunk_changes"] == {"added": 0, "removed": 0, "unchanged": first["chunks"]}
    assert index_files(cfg) == [f"{first['index_id']}.db"]


def test_changing_the_embedding_model_or_chunking_builds_a_separate_index(cfg: Config) -> None:
    base = build_index(cfg)
    other_model = cfg.with_overrides({"models": {"embedding": {"name": "fake-other"}}})
    other_chunks = cfg.with_overrides({"chunking": {"gap_window": {"max_chars": 600}}})
    with_prefix = cfg.with_overrides({"models": {"embedding": {"document_prefix": "passage: "}}})

    ids = {base["index_id"]}
    for variant in (other_model, other_chunks, with_prefix):
        stats = build_index(variant)
        assert stats["embedded"] > 0  # nothing was reused from another index
        ids.add(stats["index_id"])
    assert len(ids) == 4 and len(index_files(cfg)) == 4

    # Each config opens its own index and only its own.
    assert open_index(cfg).spec.embedding_model == "fake-embedding"
    assert open_index(other_model).spec.embedding_model == "fake-other"
    assert build_index(cfg)["embedded"] == 0  # the original is intact


def test_an_index_file_cannot_be_opened_with_different_settings(cfg: Config) -> None:
    base = build_index(cfg)
    other = cfg.with_overrides({"models": {"embedding": {"name": "fake-other"}}})
    other_id = build_index(other)["index_id"]
    # Simulate a mix-up: the file of one index under the name of another.
    shutil.copyfile(cfg.paths.index_dir / f"{base['index_id']}.db", cfg.paths.index_dir / f"{other_id}.db")
    with pytest.raises(IndexMismatch, match="never\\s+mixed"):
        open_index(other)


def test_changed_model_weights_require_an_explicit_rebuild(cfg: Config) -> None:
    build_index(cfg)

    class NewWeights(FakeEmbedder):
        def fingerprint(self) -> str:
            return "different-digest"

    embedder = NewWeights(cfg.model("embedding"))
    with pytest.raises(IndexMismatch, match="weights"):
        build_index(cfg, embedder=embedder)
    rebuilt = build_index(cfg, embedder=embedder, rebuild=True)
    assert rebuilt["embedded"] == rebuilt["vectors"] > 0


def test_vectors_of_a_different_size_are_rejected(cfg: Config) -> None:
    build_index(cfg)
    store = open_index(cfg)
    with pytest.raises(IndexMismatch, match="embedding size changed"):
        store.add_vectors(["abc"], np.ones((1, 8), dtype=np.float32))
    store.close()


def test_interrupted_embedding_resumes_where_it_stopped(cfg: Config) -> None:
    cfg = cfg.with_overrides({"models": {"embedding": {"batch_size": 16}}})
    with pytest.raises(HostUnavailable):
        build_index(cfg, embedder=FlakyEmbedder(cfg, fail_after_batches=3))
    store = open_index(cfg)
    partial = store.counts()
    store.close()
    assert partial["vectors"] == 48 and partial["pending_embeddings"] > 0

    embedder = FakeEmbedder(cfg.model("embedding"))
    done = build_index(cfg, embedder=embedder)
    assert done["pending_embeddings"] == 0
    assert embedder.calls == done["vectors"] - 48  # only the missing ones were embedded


def test_new_messages_only_touch_the_affected_chunks(tmp_path: Path) -> None:
    source = tmp_path / "source"
    cfg = make_config(tmp_path / "data", source)
    build_fixture(source, scale=0.3, until=1_750_000_000)  # mid-June 2025
    run_ingest(cfg)
    before = build_index(cfg)

    build_fixture(source, scale=0.3)
    run_ingest(cfg)
    embedder = FakeEmbedder(cfg.model("embedding"))
    after = build_index(cfg, embedder=embedder)

    changes = after["chunk_changes"]
    assert changes["added"] > 0
    assert changes["unchanged"] > 0.8 * before["chunks"]  # history was left alone
    assert embedder.calls == after["embedded"] < 0.3 * after["chunks"]
    assert after["pending_embeddings"] == 0

    # Same end state as building from scratch.
    fresh = make_config(tmp_path / "fresh", source)
    run_ingest(fresh)
    assert build_index(fresh)["chunks"] == after["chunks"]


def test_keyword_and_vector_search_respect_filters(cfg: Config) -> None:
    build_index(cfg)
    store = open_index(cfg)
    embedder = FakeEmbedder(cfg.model("embedding"))
    query = "dinner restaurant thursday"

    keyword = store.search_keyword(query, 20)
    vector = store.search_vector(embedder.embed_query(query), 20)
    assert keyword and vector
    assert [score for _, score in keyword] == sorted((s for _, s in keyword), reverse=True)
    assert [score for _, score in vector] == sorted((s for _, s in vector), reverse=True)

    conv_id = store.get_chunks([keyword[0][0]])[keyword[0][0]].conv_id
    only = Filter(conv_ids=frozenset({conv_id}))
    for results in (store.search_keyword(query, 20, only), store.search_vector(embedder.embed_query(query), 20, only)):
        assert results
        assert {c.conv_id for c in store.get_chunks([cid for cid, _ in results]).values()} == {conv_id}

    window = Filter(start_ts=1_704_067_200, end_ts=1_711_929_599)  # Jan-Mar 2024
    for results in (store.search_keyword(query, 20, window),
                    store.search_vector(embedder.embed_query(query), 20, window)):
        for chunk in store.get_chunks([cid for cid, _ in results]).values():
            assert chunk.end_ts >= 1_704_067_200 and chunk.start_ts <= 1_711_929_599

    assert store.search_keyword(query, 20, Filter(conv_ids=frozenset())) == []
    assert store.search_vector(embedder.embed_query(query), 20, Filter(conv_ids=frozenset({-1}))) == []
    store.close()


@pytest.mark.parametrize("question", [
    'what about "quotes" and (parens)?', "AND OR NOT NEAR", "c++ * : ^ -", "", "the of and",
    "what's Maya's wifi password?",
])
def test_any_question_is_a_safe_fts_query(cfg: Config, question: str) -> None:
    build_index(cfg)
    store = open_index(cfg)
    store.search_keyword(question, 5)  # must not raise an FTS5 syntax error
    store.close()
    assert '"' not in fts_query(question).replace('" OR "', "").strip('"')


def test_fts_query_drops_stopwords_and_duplicates() -> None:
    assert fts_query("What time did Maya say the flight lands, the flight?") == (
        '"time" OR "maya" OR "say" OR "flight" OR "lands"'
    )


def test_missing_index_tells_you_to_build_it(cfg: Config) -> None:
    with pytest.raises(FileNotFoundError, match="imrag index"):
        open_index(cfg)
    assert isinstance(IndexStore, type)
