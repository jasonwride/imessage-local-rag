"""Build or update the search index for the current config.

Incremental by construction: chunks are re-derived from app.db, compared to
what the index already holds by chunk key, and only texts without a vector
are embedded. Vectors are committed batch by batch, so a run interrupted by
the model host going to sleep resumes where it stopped.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from imrag.chunking import ChunkSettings, chunk_all
from imrag.config import Config
from imrag.db import open_app_db
from imrag.index.store import IndexMismatch, IndexSpec, IndexStore
from imrag.llm import Embedder, make_embedder
from imrag.log import get_logger

log = get_logger(__name__)
Progress = Callable[[int, int], None]


def index_spec(cfg: Config, settings: ChunkSettings) -> IndexSpec:
    model = cfg.model("embedding")
    return IndexSpec(
        chunker_id=settings.chunker_id,
        chunk_settings=settings.manifest(),
        embedding_model=model.name,
        embedding_slug=model.slug,
        query_prefix=model.query_prefix,
        document_prefix=model.document_prefix,
    )


def index_path(cfg: Config, spec: IndexSpec) -> Path:
    return cfg.paths.index_dir / f"{spec.index_id}.db"


def open_index(cfg: Config) -> IndexStore:
    """Open the already-built index that matches the current config."""
    app = open_app_db(cfg.paths.app_db)
    try:
        settings, _ = chunk_all(app, cfg)
    finally:
        app.close()
    spec = index_spec(cfg, settings)
    return IndexStore.open(index_path(cfg, spec), spec)


def build_index(
    cfg: Config,
    *,
    embedder: Embedder | None = None,
    rebuild: bool = False,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """Chunk app.db, sync the index, embed what is missing. Returns aggregate stats."""
    started = time.time()
    embedder = embedder or make_embedder(cfg)
    app = open_app_db(cfg.paths.app_db)
    try:
        settings, chunks = chunk_all(app, cfg)
        spec = index_spec(cfg, settings)
        path = index_path(cfg, spec)
        if rebuild:
            for suffix in ("", "-wal", "-shm"):
                Path(str(path) + suffix).unlink(missing_ok=True)
        store = IndexStore.open(path, spec, create=True)
        try:
            # Same model name, different weights (e.g. after `ollama pull`): refuse to mix.
            fingerprint = embedder.fingerprint()
            stored = store.manifest("embedding_fingerprint")
            if stored and fingerprint and stored != fingerprint:
                raise IndexMismatch(
                    f"the weights behind {spec.embedding_model!r} changed since this index was built. "
                    "Run `imrag index --rebuild` to re-embed with the new weights."
                )

            sync = store.sync_chunks(chunks)
            chunk_seconds = time.time() - started

            pending = store.texts_without_vectors()
            batch_size = max(1, cfg.model("embedding").batch_size)
            embed_started = time.time()
            for start in range(0, len(pending), batch_size):
                batch = pending[start : start + batch_size]
                vectors = embedder.embed_documents([text for _, text in batch])
                store.add_vectors([text_hash for text_hash, _ in batch], vectors)
                if progress:
                    progress(min(start + batch_size, len(pending)), len(pending))
            embed_seconds = time.time() - embed_started

            if fingerprint:
                store.set_manifest("embedding_fingerprint", fingerprint)
            store.set_manifest("updated_at", str(int(time.time())))
            store.conn.commit()
            pruned = store.prune_vectors()

            stats: dict[str, Any] = {
                "index_id": spec.index_id,
                "chunker": settings.strategy,
                "embedding_model": spec.embedding_model,
                "chunk_changes": sync,
                "embedded": len(pending),
                "vectors_pruned": pruned,
                "chunk_seconds": round(chunk_seconds, 2),
                "embed_seconds": round(embed_seconds, 2),
                "embeds_per_second": round(len(pending) / embed_seconds, 1) if pending and embed_seconds > 0 else None,
                **store.counts(),
            }
            log.info("index %s: %s", spec.index_id, {k: v for k, v in stats.items() if k != "index_id"})
            return stats
        finally:
            store.close()
    finally:
        app.close()
