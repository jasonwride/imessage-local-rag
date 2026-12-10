"""One search index = one SQLite file, built with exactly one chunker and one embedding model.

The file holds the chunks, an FTS5 keyword index over them, and one vector
per distinct chunk text. Its `manifest` table records how it was built; an
index is only ever opened by a config that matches its manifest, so vectors
from two models (or two chunkings) can never end up in the same store.

Vector search is an exact matrix product in numpy. At this scale (tens of
thousands of chunks) that takes milliseconds and needs no extension.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from imrag.chunking import Chunk
from imrag.db import connect
from imrag.llm.base import Vectors

FTS_TOKENIZER = "porter unicode61 remove_diacritics 2"

_SCHEMA = f"""
CREATE TABLE manifest (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE chunks (
    chunk_id   INTEGER PRIMARY KEY,
    key        TEXT NOT NULL UNIQUE,     -- conv:first_msg:last_msg:text_hash
    conv_id    INTEGER NOT NULL,
    start_ts   INTEGER NOT NULL,
    end_ts     INTEGER NOT NULL,
    n_messages INTEGER NOT NULL,
    text       TEXT NOT NULL,
    text_hash  TEXT NOT NULL
);
CREATE INDEX chunks_hash ON chunks(text_hash);
CREATE INDEX chunks_conv ON chunks(conv_id, start_ts);
CREATE TABLE chunk_messages (
    chunk_id INTEGER NOT NULL,
    msg_id   INTEGER NOT NULL,
    guid     TEXT NOT NULL,
    PRIMARY KEY (chunk_id, msg_id)
) WITHOUT ROWID;
CREATE INDEX chunk_messages_guid ON chunk_messages(guid);
CREATE VIRTUAL TABLE chunks_fts USING fts5(text, tokenize = '{FTS_TOKENIZER}');
CREATE TABLE vectors (text_hash TEXT PRIMARY KEY, vec BLOB NOT NULL) WITHOUT ROWID;
"""

# Words that carry no retrieval signal in a question.
_STOPWORDS = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "did", "do", "does", "for", "from", "had", "has", "have", "he", "her", "his", "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "of", "on", "or", "our", "she", "so", "than", "that", "the", "their", "them", "then", "there", "these", "they", "this", "to", "up", "us", "was", "we", "were", "what", "when", "where", "which", "who", "whom", "whose", "why", "will", "with", "would", "you", "your", "about", "again", "according"]
)
_TOKEN = re.compile(r"\w+", re.UNICODE)


class IndexMismatch(Exception):
    """The index on disk was built with different settings or model weights."""


@dataclass(frozen=True)
class IndexSpec:
    """Everything that determines an index's contents. Its id names the file."""

    chunker_id: str
    chunk_settings: dict[str, Any]
    embedding_model: str
    embedding_slug: str
    query_prefix: str
    document_prefix: str
    fts_tokenizer: str = FTS_TOKENIZER

    @property
    def index_id(self) -> str:
        suffix = ""
        if self.query_prefix or self.document_prefix:
            digest = hashlib.sha1((self.query_prefix + "\x00" + self.document_prefix).encode()).hexdigest()
            suffix = "-" + digest[:6]
        return f"{self.chunker_id}__{self.embedding_slug}{suffix}"


@dataclass(frozen=True)
class Filter:
    """Metadata restriction applied to both keyword and vector search."""

    conv_ids: frozenset[int] | None = None
    start_ts: int | None = None  # keep chunks that overlap [start_ts, end_ts]
    end_ts: int | None = None

    @property
    def is_empty(self) -> bool:
        return self.conv_ids is None and self.start_ts is None and self.end_ts is None


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: int
    conv_id: int
    start_ts: int
    end_ts: int
    n_messages: int
    text: str


def fts_query(question: str) -> str:
    """Turn free text into a safe FTS5 query: quoted content words joined with OR."""
    tokens = [t for t in _TOKEN.findall(question.lower()) if t not in _STOPWORDS]
    seen: dict[str, None] = dict.fromkeys(tokens)
    return " OR ".join(f'"{token}"' for token in seen)


class IndexStore:
    def __init__(self, conn: sqlite3.Connection, path: Path, spec: IndexSpec) -> None:
        self.conn = conn
        self.path = path
        self.spec = spec
        self._matrix: tuple[np.ndarray[Any, Any], ...] | None = None
        self._row_of: dict[int, int] | None = None

    # -- lifecycle ------------------------------------------------------------
    @classmethod
    def open(cls, path: Path, spec: IndexSpec, *, create: bool = False) -> IndexStore:
        """Open the index at `path`, verifying it was built with `spec`."""
        if not path.exists():
            if not create:
                raise FileNotFoundError(f"index {spec.index_id} has not been built; run `imrag index`")
            conn = connect(path)
            conn.executescript(_SCHEMA)
            store = cls(conn, path, spec)
            for key, value in asdict(spec).items():
                store.set_manifest(key, json.dumps(value, sort_keys=True))
            store.set_manifest("created_at", str(int(time.time())))
            conn.commit()
            return store

        conn = connect(path)
        store = cls(conn, path, spec)
        for key, value in asdict(spec).items():
            stored = store.manifest(key)
            if stored != json.dumps(value, sort_keys=True):
                conn.close()
                raise IndexMismatch(
                    f"index file {path.name} was built with a different {key}. Indexes are never "
                    "mixed: delete the file or run `imrag index --rebuild`."
                )
        return store

    def close(self) -> None:
        self.conn.close()

    def manifest(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM manifest WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_manifest(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO manifest(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # -- building -------------------------------------------------------------
    def sync_chunks(self, chunks: Iterable[Chunk]) -> dict[str, int]:
        """Make the stored chunks equal `chunks`, touching only what changed."""
        existing = {row[0]: row[1] for row in self.conn.execute("SELECT key, chunk_id FROM chunks")}
        seen: set[str] = set()
        added = 0
        with self.conn:
            for chunk in chunks:
                key = chunk.key
                if key in seen:
                    continue
                seen.add(key)
                if key in existing:
                    continue
                cur = self.conn.execute(
                    "INSERT INTO chunks(key, conv_id, start_ts, end_ts, n_messages, text, text_hash) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (key, chunk.conv_id, chunk.start_ts, chunk.end_ts, len(chunk.msg_ids), chunk.text,
                     chunk.text_hash),
                )
                chunk_id = cur.lastrowid
                self.conn.execute("INSERT INTO chunks_fts(rowid, text) VALUES (?, ?)", (chunk_id, chunk.text))
                self.conn.executemany(
                    "INSERT INTO chunk_messages(chunk_id, msg_id, guid) VALUES (?, ?, ?)",
                    [(chunk_id, msg_id, guid) for msg_id, guid in zip(chunk.msg_ids, chunk.guids, strict=True)],
                )
                added += 1
            stale = [chunk_id for key, chunk_id in existing.items() if key not in seen]
            for chunk_id in stale:
                self.conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (chunk_id,))
                self.conn.execute("DELETE FROM chunk_messages WHERE chunk_id = ?", (chunk_id,))
                self.conn.execute("DELETE FROM chunks WHERE chunk_id = ?", (chunk_id,))
        self._matrix = None
        self._row_of = None
        return {"added": added, "removed": len(stale), "unchanged": len(existing) - len(stale)}

    def texts_without_vectors(self) -> list[tuple[str, str]]:
        """(text_hash, text) for every distinct chunk text that still needs embedding."""
        return [
            (row[0], row[1])
            for row in self.conn.execute(
                "SELECT c.text_hash, MIN(c.text) FROM chunks c "
                "WHERE NOT EXISTS (SELECT 1 FROM vectors v WHERE v.text_hash = c.text_hash) "
                "GROUP BY c.text_hash ORDER BY MIN(c.chunk_id)"
            )
        ]

    def add_vectors(self, hashes: Sequence[str], vectors: Vectors) -> None:
        if len(hashes) != len(vectors):
            raise ValueError("one vector per text hash is required")
        dim = int(vectors.shape[1])
        stored_dim = self.manifest("dim")
        if stored_dim is None:
            self.set_manifest("dim", str(dim))
        elif int(stored_dim) != dim:
            raise IndexMismatch(
                f"embedding size changed from {stored_dim} to {dim}: the model behind "
                f"{self.spec.embedding_model!r} is not the one this index was built with"
            )
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO vectors(text_hash, vec) VALUES (?, ?)",
                [(h, np.asarray(v, dtype=np.float32).tobytes()) for h, v in zip(hashes, vectors, strict=True)],
            )
        self._matrix = None
        self._row_of = None

    def prune_vectors(self) -> int:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM vectors WHERE text_hash NOT IN (SELECT text_hash FROM chunks)"
            )
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        def scalar(sql: str) -> int:
            return int(self.conn.execute(sql).fetchone()[0])

        return {
            "chunks": scalar("SELECT COUNT(*) FROM chunks"),
            "vectors": scalar("SELECT COUNT(*) FROM vectors"),
            "pending_embeddings": len(self.texts_without_vectors()),
            "dim": int(self.manifest("dim") or 0),
        }

    # -- search ---------------------------------------------------------------
    def _load_matrix(self) -> tuple[np.ndarray[Any, Any], ...]:
        """(chunk_ids, conv_ids, start_ts, end_ts, matrix) for all embedded chunks, cached."""
        if self._matrix is None:
            rows = self.conn.execute(
                "SELECT c.chunk_id, c.conv_id, c.start_ts, c.end_ts, v.vec FROM chunks c "
                "JOIN vectors v USING (text_hash) ORDER BY c.chunk_id"
            ).fetchall()
            dim = int(self.manifest("dim") or 0)
            matrix = np.zeros((len(rows), dim), dtype=np.float32)
            for i, row in enumerate(rows):
                matrix[i] = np.frombuffer(row[4], dtype=np.float32)
            self._matrix = (
                np.array([row[0] for row in rows], dtype=np.int64),
                np.array([row[1] for row in rows], dtype=np.int64),
                np.array([row[2] for row in rows], dtype=np.int64),
                np.array([row[3] for row in rows], dtype=np.int64),
                matrix,
            )
        return self._matrix

    def search_vector(self, query: Vectors, limit: int, flt: Filter | None = None) -> list[tuple[int, float]]:
        """Top `limit` chunks by cosine similarity: [(chunk_id, score)], best first."""
        chunk_ids, conv_ids, start_ts, end_ts, matrix = self._load_matrix()
        if len(chunk_ids) == 0:
            return []
        scores = matrix @ np.asarray(query, dtype=np.float32)
        if flt is not None and not flt.is_empty:
            mask = np.ones(len(chunk_ids), dtype=bool)
            if flt.conv_ids is not None:
                mask &= np.isin(conv_ids, list(flt.conv_ids))
            if flt.start_ts is not None:
                mask &= end_ts >= flt.start_ts
            if flt.end_ts is not None:
                mask &= start_ts <= flt.end_ts
            scores = np.where(mask, scores, -np.inf)
        limit = min(limit, len(scores))
        top = np.argpartition(-scores, limit - 1)[:limit]
        top = top[np.argsort(-scores[top], kind="stable")]
        return [(int(chunk_ids[i]), float(scores[i])) for i in top if np.isfinite(scores[i])]

    def search_keyword(self, question: str, limit: int, flt: Filter | None = None) -> list[tuple[int, float]]:
        """Top `limit` chunks by BM25: [(chunk_id, score)], best first (higher is better)."""
        match = fts_query(question)
        if not match:
            return []
        where: list[str] = ["chunks_fts MATCH ?"]
        params: list[str | int] = [match]
        if flt is not None:
            if flt.conv_ids is not None:
                if not flt.conv_ids:
                    return []
                where.append(f"c.conv_id IN ({','.join('?' * len(flt.conv_ids))})")
                params.extend(sorted(flt.conv_ids))
            if flt.start_ts is not None:
                where.append("c.end_ts >= ?")
                params.append(flt.start_ts)
            if flt.end_ts is not None:
                where.append("c.start_ts <= ?")
                params.append(flt.end_ts)
        rows = self.conn.execute(
            "SELECT c.chunk_id, -bm25(chunks_fts) FROM chunks_fts JOIN chunks c ON c.chunk_id = chunks_fts.rowid "
            f"WHERE {' AND '.join(where)} ORDER BY bm25(chunks_fts), c.chunk_id LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [(int(row[0]), float(row[1])) for row in rows]

    def vector_scores(self, query: Vectors, chunk_ids: Sequence[int]) -> dict[int, float]:
        """Cosine similarity of `query` to specific chunks (those that have a vector)."""
        ids, _, _, _, matrix = self._load_matrix()
        if self._row_of is None:
            self._row_of = {int(chunk_id): row for row, chunk_id in enumerate(ids)}
        rows = [(chunk_id, self._row_of[chunk_id]) for chunk_id in chunk_ids if chunk_id in self._row_of]
        if not rows:
            return {}
        scores = matrix[[row for _, row in rows]] @ np.asarray(query, dtype=np.float32)
        return {chunk_id: float(score) for (chunk_id, _), score in zip(rows, scores, strict=True)}

    def keyword_scores(self, question: str, chunk_ids: Sequence[int]) -> dict[int, float]:
        """BM25 score of specific chunks for `question`; chunks matching no keyword are absent."""
        match = fts_query(question)
        if not match or not chunk_ids:
            return {}
        rows = self.conn.execute(
            "SELECT rowid, -bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ? "
            f"AND rowid IN ({','.join('?' * len(chunk_ids))})",
            [match, *chunk_ids],
        )
        return {int(row[0]): float(row[1]) for row in rows}

    # -- reading --------------------------------------------------------------
    def embedded(self) -> tuple[np.ndarray[Any, Any], ...]:
        """(chunk_ids, conv_ids, start_ts, end_ts, matrix) for every chunk with a vector.

        Loaded once and cached (the same arrays search uses). Row i of `matrix` is the
        unit-length vector of chunk_ids[i].
        """
        return self._load_matrix()

    def chunks_overlapping(self, start_ts: int, end_ts: int, limit: int) -> list[ChunkRow]:
        """Chunks that overlap [start_ts, end_ts), the ones with the most messages first."""
        rows = self.conn.execute(
            "SELECT chunk_id, conv_id, start_ts, end_ts, n_messages, text FROM chunks "
            "WHERE start_ts < ? AND end_ts >= ? ORDER BY n_messages DESC, start_ts LIMIT ?",
            (end_ts, start_ts, limit),
        )
        return [ChunkRow(*row) for row in rows]

    def chunk_ids_with(self, min_messages: int) -> list[int]:
        """Ids of every chunk with at least `min_messages` messages, in id order."""
        return [row[0] for row in self.conn.execute(
            "SELECT chunk_id FROM chunks WHERE n_messages >= ? ORDER BY chunk_id", (min_messages,)
        )]

    def size_quantile(self, q: float) -> int:
        """The message count that a fraction `q` of chunks are at or below (0 if there are none)."""
        total = int(self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        if total == 0:
            return 0
        row = self.conn.execute(
            "SELECT n_messages FROM chunks ORDER BY n_messages LIMIT 1 OFFSET ?", (min(total - 1, int(q * total)),)
        ).fetchone()
        return int(row[0])

    def get_chunks(self, chunk_ids: Sequence[int]) -> dict[int, ChunkRow]:
        if not chunk_ids:
            return {}
        rows = self.conn.execute(
            "SELECT chunk_id, conv_id, start_ts, end_ts, n_messages, text FROM chunks "
            f"WHERE chunk_id IN ({','.join('?' * len(chunk_ids))})",
            list(chunk_ids),
        )
        return {row[0]: ChunkRow(*row) for row in rows}

    def chunk_messages(self, chunk_ids: Sequence[int]) -> dict[int, list[tuple[int, str]]]:
        """chunk_id -> [(msg_id, guid)] in message order."""
        out: dict[int, list[tuple[int, str]]] = {chunk_id: [] for chunk_id in chunk_ids}
        if not chunk_ids:
            return out
        for chunk_id, msg_id, guid in self.conn.execute(
            "SELECT chunk_id, msg_id, guid FROM chunk_messages "
            f"WHERE chunk_id IN ({','.join('?' * len(chunk_ids))}) ORDER BY chunk_id, msg_id",
            list(chunk_ids),
        ):
            out[chunk_id].append((msg_id, guid))
        return out
