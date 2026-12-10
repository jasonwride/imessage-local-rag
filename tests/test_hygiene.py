"""Project-wide guarantees: no data in git, one network module, no invisible characters."""

from __future__ import annotations

import re
import subprocess
import unicodedata

import pytest

from imrag.config import REPO_ROOT

SRC = REPO_ROOT / "src" / "imrag"

# Paths that must never be committed. Checked against .gitignore with `git check-ignore`.
PRIVATE_PATHS = [
    "data/app.db",
    "data/app.db-wal",
    "data/snapshots/chat.db",
    "data/indexes/gap_window-12345678__bge-m3.db",
    "data/eval/questions.jsonl",
    "data/eval/runs/20260101-000000_run.json",
    "data/logs/imrag.log",
    "data/synthetic/source/chat.db",
    "data/archive/legacy-2026-11/chroma_db/chroma.sqlite3",
    "data/archive/legacy-2026-11/exported_chats_with_names/someone.txt",
    "config.local.toml",
    "contacts.local.json",
    ".env",
    "chat.db",
    "anywhere/export.jsonl",
    "anywhere/debug.log",
    "anywhere/vectors.npy",
    "anywhere/AddressBook-v22.abcddb",
]


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False)


@pytest.fixture(scope="module")
def in_git_repo() -> None:
    if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
        pytest.skip("not a git checkout")


@pytest.mark.parametrize("path", PRIVATE_PATHS)
def test_private_paths_are_gitignored(in_git_repo: None, path: str) -> None:
    assert _git("check-ignore", "-q", path).returncode == 0, f"{path} is not ignored"


def test_no_data_files_are_tracked(in_git_repo: None) -> None:
    tracked = _git("ls-files").stdout.splitlines()
    data_like = re.compile(r"(^data/|\.(db|sqlite3?|jsonl|npy|npz|pkl|parquet|csv|log|abcddb)$|^\.env$)")
    assert [path for path in tracked if data_like.search(path)] == []


def test_only_the_ollama_module_touches_the_network() -> None:
    """Every outbound connection goes through imrag/llm/ollama.py, where the local-only guards are."""
    network = re.compile(
        r"^\s*(?:import|from)\s+(httpx|requests|urllib\.request|urllib3|aiohttp|http\.client|socket|ftplib|smtplib)\b",
        re.MULTILINE,
    )
    offenders = {
        str(path.relative_to(SRC)): sorted(set(network.findall(path.read_text())))
        for path in SRC.rglob("*.py")
        if network.search(path.read_text())
    }
    assert offenders == {"llm/ollama.py": ["httpx", "socket"]}


def test_pillow_is_only_used_to_draw_the_synthetic_photos() -> None:
    """Pillow is a dev dependency: the app must run without it."""
    pil = re.compile(r"^\s*(?:import|from)\s+PIL\b", re.MULTILINE)
    users = sorted(str(path.relative_to(SRC)) for path in SRC.rglob("*.py") if pil.search(path.read_text()))
    assert users == ["fixture/photos.py"]
    top_level = re.compile(r"^(?:import|from)\s+PIL\b", re.MULTILINE)  # inside functions only
    assert not top_level.search((SRC / "fixture" / "photos.py").read_text())


_PLACEHOLDERS = {0xFFFC, 0xFFFD, 0xFEFF}  # object replacement, replacement char, byte-order mark


def test_source_has_no_invisible_characters() -> None:
    """Placeholders like U+FFFC must be written as escapes, or the code cannot be read."""
    problems = []
    for path in [*SRC.rglob("*.py"), *(REPO_ROOT / "tests").rglob("*.py"), REPO_ROOT / "config.toml"]:
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            for char in line:
                if ord(char) in _PLACEHOLDERS or (unicodedata.category(char) in ("Cc", "Cf") and char != "\t"):
                    problems.append(f"{path.relative_to(REPO_ROOT)}:{number} U+{ord(char):04X}")
    assert problems == []


def test_committed_config_points_only_at_local_hosts() -> None:
    from imrag.config import load_config
    from imrag.llm.ollama import assert_local_url

    cfg = load_config(REPO_ROOT, use_local=False)
    for url in cfg.section("hosts").values():
        if url:
            assert_local_url(str(url))
    assert cfg.section("api")["host"] == "127.0.0.1"
