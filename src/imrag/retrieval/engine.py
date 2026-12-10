"""`RagEngine`: everything needed to search and answer, opened once from config.

Used by the CLI, the eval harness and the local API so that all three run
exactly the same retrieval and answering code.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.config import Config
from imrag.db import open_app_db
from imrag.index import IndexStore, open_index
from imrag.llm import Embedder, Generator, make_embedder, make_generator, make_scorer
from imrag.retrieval.answer import Answer, answer_question
from imrag.retrieval.followup import Turn, standalone_question
from imrag.retrieval.rerank import LLMReranker, ScoreReranker
from imrag.retrieval.search import RetrievalSettings, Retriever, SearchResult


class RagEngine:
    def __init__(
        self,
        cfg: Config,
        app: sqlite3.Connection,
        store: IndexStore,
        embedder: Embedder,
        answerer: Generator | None = None,
        reranker: Any | None = None,
    ) -> None:
        self.cfg = cfg
        self.app = app
        self.store = store
        self.settings = RetrievalSettings.from_config(cfg)
        chunk_settings = json.loads(store.manifest("chunk_settings") or "{}")
        self.tz = ZoneInfo(chunk_settings.get("timezone", "UTC"))
        self.my_name = str(chunk_settings.get("my_name", "Me"))
        self._answerer = answerer
        self.retriever = Retriever(
            store, embedder, app, self.settings, reranker=reranker if self.settings.rerank else None
        )

    @classmethod
    def open(cls, cfg: Config, *, embedder: Embedder | None = None,
             answerer: Generator | None = None, reranker: Generator | None = None) -> RagEngine:
        """Open the index that matches `cfg` (it must already be built).

        `reranker` lets a test supply the chat model for listwise reranking;
        otherwise the configured reranker (if enabled) is built from config.
        """
        store = open_index(cfg)
        app = open_app_db(cfg.paths.app_db)
        settings = RetrievalSettings.from_config(cfg)
        rerank: Any | None = None
        if settings.rerank:
            if reranker is not None:
                rerank = LLMReranker(reranker)
            elif settings.reranker == "decision":
                rerank = ScoreReranker(make_scorer(cfg, "reranker"))
            else:
                rerank = LLMReranker(make_generator(cfg, "reranker"))
        return cls(cfg, app, store, embedder or make_embedder(cfg), answerer, rerank)

    def close(self) -> None:
        self.store.close()
        self.app.close()

    def search(self, question: str, *, now: datetime | None = None, top_k: int | None = None) -> SearchResult:
        return self.retriever.search(question, now=now, top_k=top_k)

    def ask(self, question: str, *, history: list[Turn] | None = None, now: datetime | None = None) -> Answer:
        """Answer `question`. With `history` (earlier exchanges in this conversation, oldest first)
        it is a follow-up: it is first rewritten to stand on its own, and the answer's
        `question` is that rewrite."""
        if self._answerer is None:
            self._answerer = make_generator(self.cfg, "answer")
        if history:
            question = standalone_question(self._answerer, question, history)
        answer_cfg = self.cfg.section("answer")
        return answer_question(
            self.search(question, now=now),
            app=self.app,
            store=self.store,
            generator=self._answerer,
            tz=self.tz,
            my_name=self.my_name,
            max_context_chars=int(answer_cfg.get("max_context_chars", 9000)),
            min_vector_score=float(self.cfg.section("retrieval").get("min_vector_score", 0.0)),
            now=now,
        )
