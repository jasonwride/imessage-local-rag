"""Shared test fixtures. Everything runs on the synthetic chat.db and fake models:
no real messages, no network.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from imrag.config import REPO_ROOT, Config, load_config
from imrag.eval.dataset import eval_set_path
from imrag.fixture import FixtureResult, build_fixture
from imrag.index import build_index
from imrag.ingest.pipeline import run_ingest

FAKE_MODELS: dict[str, Any] = {
    role: {"backend": "fake", "name": f"fake-{role}"}
    for role in ("embedding", "answer", "summarizer", "proposer", "judge", "reranker", "reviewer", "captioner")
}


def make_config(data_dir: Path, source: Path, extra: dict[str, Any] | None = None) -> Config:
    """A Config whose data lives in `data_dir` and whose chat.db is the fixture in `source`."""
    overrides: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "chat_db": str(source / "chat.db"),
            "addressbook_dir": str(source / "AddressBook"),
            "contacts_override": str(source / "contacts.local.json"),
            "attachments_home": str(source / "home"),
        },
        "models": FAKE_MODELS,
        "chunking": {"timezone": "UTC"},
    }
    cfg = load_config(REPO_ROOT, overrides, use_local=False)
    return cfg.with_overrides(extra) if extra else cfg


@pytest.fixture(scope="session")
def fixture_small(tmp_path_factory: pytest.TempPathFactory) -> FixtureResult:
    """A small synthetic source (all facts and edge cases, little small talk). Read-only."""
    return build_fixture(tmp_path_factory.mktemp("source"), scale=0.3)


@pytest.fixture(scope="session")
def ingested_template(
    tmp_path_factory: pytest.TempPathFactory, fixture_small: FixtureResult
) -> tuple[Path, dict[str, Any]]:
    """Ingest the small fixture once per test session; tests copy the result."""
    data_dir = tmp_path_factory.mktemp("ingested")
    stats = run_ingest(make_config(data_dir, fixture_small.root))
    return data_dir, stats


@pytest.fixture
def cfg(tmp_path: Path, fixture_small: FixtureResult, ingested_template: tuple[Path, dict[str, Any]]) -> Config:
    """A private, already-ingested copy of the small fixture."""
    data_dir = tmp_path / "data"
    shutil.copytree(ingested_template[0], data_dir)
    return make_config(data_dir, fixture_small.root)


@pytest.fixture(scope="session")
def indexed_template(
    tmp_path_factory: pytest.TempPathFactory, fixture_small: FixtureResult,
    ingested_template: tuple[Path, dict[str, Any]],
) -> Path:
    """The ingested fixture plus a built index (fake embedder) and its eval set, built once."""
    data_dir = tmp_path_factory.mktemp("indexed") / "data"
    shutil.copytree(ingested_template[0], data_dir)
    config = make_config(data_dir, fixture_small.root)
    build_index(config)
    target = eval_set_path(config)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fixture_small.eval_path, target)
    return data_dir


@pytest.fixture
def indexed_cfg(tmp_path: Path, fixture_small: FixtureResult, indexed_template: Path) -> Config:
    """A private copy of the ingested + indexed fixture."""
    data_dir = tmp_path / "data"
    shutil.copytree(indexed_template, data_dir)
    return make_config(data_dir, fixture_small.root)


@pytest.fixture
def dash_cfg(indexed_cfg: Config) -> Config:
    """Indexed fixture + finished summaries + built dashboard tables."""
    from imrag.dashboard.build import build_dashboard
    from imrag.db import open_app_db
    from imrag.llm.fake import FakeGenerator
    from imrag.summarize.queue import SummaryQueue
    from tests.test_summarize import Model

    cfg = indexed_cfg.with_overrides(
        {"summarize": {"max_input_chars": 300, "thread_days": 365, "thread_min_messages": 2}}
    )
    conn = open_app_db(cfg.paths.app_db)
    SummaryQueue(cfg, conn, FakeGenerator(cfg.model("summarizer"), Model())).run()
    conn.close()
    build_dashboard(cfg)
    return cfg


@pytest.fixture
def client(dash_cfg: Config) -> TestClient:
    """The local API over `dash_cfg`."""
    from imrag.dashboard.api import create_app

    return TestClient(create_app(dash_cfg))
