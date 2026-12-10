"""End-to-end smoke test: every pipeline stage through the real command-line entry point.

Runs in a temporary project root (its own config and data directory) with
fake models, so it touches neither the repository's data nor the network.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from imrag.cli import main, parse_overrides
from imrag.config import REPO_ROOT, ConfigError

FAKE_MODELS = "\n".join(
    f'[models.{role}]\nbackend = "fake"\nname = "fake-{role}"\n'
    for role in ("embedding", "answer", "summarizer", "proposer", "judge", "reranker", "reviewer", "captioner")
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copyfile(REPO_ROOT / "config.toml", tmp_path / "config.toml")
    # No real hosts either: the suite must never open a connection, not even to localhost.
    (tmp_path / "config.local.toml").write_text(
        FAKE_MODELS + '\n[chunking]\ntimezone = "UTC"\n[hosts]\nmac = ""\n'
    )
    monkeypatch.setenv("IMRAG_ROOT", str(tmp_path))
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = main(list(args))
    return code, capsys.readouterr().out


def test_whole_pipeline_from_the_command_line(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = run(capsys, "fixture", "--scale", "0.3")
    assert code == 0 and json.loads(out)["eval_questions"] > 100

    code, out = run(capsys, "--synthetic", "ingest")
    assert code == 0 and json.loads(out)["totals"]["messages"] > 1000

    code, out = run(capsys, "--synthetic", "index")
    index = json.loads(out)
    assert code == 0 and index["pending_embeddings"] == 0 and index["embedding_model"] == "fake-embedding"

    code, out = run(capsys, "--synthetic", "status")
    status = json.loads(out)
    assert code == 0 and status["indexes"] == [f"{index['index_id']}.db"]
    assert status["eval_set"]["status"]["approved"] > 100

    code, out = run(capsys, "--synthetic", "models")
    models = json.loads(out)
    assert code == 0 and models["roles"]["embedding"] == {"model": "fake-embedding", "host": "fake", "installed": None}
    assert models["hosts"] == {"mac": {"url": "", "status": "not configured"},
                               "pc": {"url": "", "status": "not configured"}}

    assert main(["--synthetic", "models", "--check"]) == 0  # fake backends count as ready
    capsys.readouterr()

    code, out = run(capsys, "--synthetic", "search", "dinner with Maya", "-k", "3")
    assert code == 0 and out.count("chunk ") == 3 and "Maya" not in out.split("\n", 1)[1]  # ids only, no text

    code, out = run(capsys, "--synthetic", "eval", "run", "--limit", "20", "--name", "smoke")
    report = json.loads(out)
    assert code == 0 and report["trust"] == "SYNTHETIC fixture" and "records" not in report["retrieval"]

    code, out = run(capsys, "--synthetic", "eval", "experiment", "fusion")
    assert code == 0 and "| vector only |" in out and "baseline" in out

    code, out = run(capsys, "--synthetic", "summarize", "plan")
    assert code == 0 and json.loads(out)["plan"]["pending"] > 0

    code, out = run(capsys, "--synthetic", "captions", "run", "--limit", "5")
    captions = json.loads(out)
    assert code == 0 and captions["stopped"] == "limit reached" and captions["model"] == "fake-captioner"
    assert captions["processed"]["done"] == 5 and captions["jobs"]["pending"] > 0
    code, out = run(capsys, "--synthetic", "captions", "check")
    check = json.loads(out)
    assert code == 0 and check["jobs"] == captions["jobs"] and check["against_truth"]["photos_scored"] == 5

    code, out = run(capsys, "--synthetic", "dashboard", "build")
    assert code == 0 and json.loads(out)["totals"]["conversations"] == 19

    # All of it landed under the temporary root's synthetic data directory, nowhere else.
    assert (project / "data" / "synthetic" / "app.db").exists()
    assert not (project / "data" / "app.db").exists()


def test_helpful_errors_instead_of_tracebacks(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["status"]) == 1  # nothing ingested yet
    assert "imrag ingest" in capsys.readouterr().out

    main(["fixture", "--scale", "0.3"])
    main(["--synthetic", "ingest"])
    capsys.readouterr()
    assert main(["--synthetic", "search", "anything"]) == 2  # index not built
    assert "imrag index" in capsys.readouterr().err

    assert main(["--synthetic", "eval", "experiment", "no-such-experiment"]) == 2
    assert "unknown experiment" in capsys.readouterr().err

    # A host that is not on the local network is refused before anything is sent.
    (project / "config.local.toml").write_text(
        '[hosts]\npc = "https://203.0.113.10"\n[models.embedding]\nhost = "pc"\n[chunking]\ntimezone = "UTC"\n'
    )
    assert main(["--synthetic", "index"]) == 2
    assert "Refused for privacy" in capsys.readouterr().err

    # A real backend whose host is not configured is "not ready".
    (project / "config.local.toml").write_text('[hosts]\nmac = ""\n')
    assert main(["models", "--check"]) == 3
    assert "Not ready" in capsys.readouterr().err

    (project / "config.local.toml").write_text('[models.embedding]\nhost = "pc"\n')
    assert main(["--synthetic", "index"]) == 2
    assert "config.local.toml" in capsys.readouterr().err  # the PC host is not set: says how to fix it


def test_set_overrides_config_for_one_run(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert parse_overrides(["models.answer.name=gemma4:12b", "retrieval.top_k=5", "retrieval.rerank=true",
                            'eval.ks=[1, 5]']) == {
        "models": {"answer": {"name": "gemma4:12b"}},
        "retrieval": {"top_k": 5, "rerank": True},
        "eval": {"ks": [1, 5]},
    }
    with pytest.raises(ConfigError, match="key=value"):
        parse_overrides(["no-equals-sign"])

    main(["fixture", "--scale", "0.3"])
    main(["--synthetic", "ingest"])
    capsys.readouterr()
    assert main(["--synthetic", "--set", "models.embedding.name=another-fake", "index"]) == 0
    assert json.loads(capsys.readouterr().out)["embedding_model"] == "another-fake"
    assert main(["--synthetic", "index"]) == 0  # the default config is untouched and gets its own index
    assert json.loads(capsys.readouterr().out)["embedding_model"] == "fake-embedding"


def test_content_commands_refuse_inside_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from imrag.cli import inside_claude

    monkeypatch.setenv("CLAUDECODE", "1")
    assert inside_claude()
    for argv in (["ask", "anything"], ["eval", "label"], ["search", "x", "--show-text"],
                 ["summarize", "show"], ["captions", "show"]):
        assert main(argv) == 2
        assert "Refused for privacy" in capsys.readouterr().err

    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setenv("__CFBundleIdentifier", "com.anthropic.claudefordesktop")
    assert inside_claude()
    monkeypatch.setenv("__CFBundleIdentifier", "com.apple.Terminal")
    assert not inside_claude()
