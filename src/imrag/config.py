"""Configuration: one place for every path, host, model and tuning knob.

`config.toml` holds committed defaults; `config.local.toml` (gitignored) is
deep-merged over it. Code never hardcodes a model name or host — it asks this
module. Tests build `Config` objects directly via `load_config(overrides=...)`.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_ROLES = ("embedding", "answer", "summarizer", "proposer", "judge", "reranker", "reviewer", "captioner")


class ConfigError(Exception):
    """Raised for a missing or inconsistent setting, with a fix-it message."""


@dataclass(frozen=True)
class ModelSpec:
    """Everything needed to call one model. Built from `[models.<role>]`."""

    role: str
    backend: str  # "ollama" | "fake"
    name: str
    host_key: str  # key into [hosts], kept for error messages
    host_url: str  # resolved URL ("" for the fake backend)
    options: dict[str, Any] = field(default_factory=dict)
    think: bool | None = None  # for reasoning models; None = model default
    batch_size: int = 32  # embedding only
    query_prefix: str = ""  # embedding only
    document_prefix: str = ""  # embedding only

    @property
    def slug(self) -> str:
        """Filesystem-safe model name, e.g. 'qwen3-embedding:0.6b' -> 'qwen3-embedding-0.6b'."""
        return "".join(c if c.isalnum() or c in "._-" else "-" for c in self.name).strip("-")


@dataclass(frozen=True)
class Paths:
    root: Path
    data_dir: Path
    chat_db: Path
    addressbook_dir: Path
    contacts_override: Path
    attachments_home: Path  # what "~" means in attachment paths stored in chat.db

    @property
    def app_db(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def snapshot_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "indexes"

    @property
    def eval_dir(self) -> Path:
        return self.data_dir / "eval"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def fixture_dir(self) -> Path:
        return self.data_dir / "fixture"


@dataclass(frozen=True)
class Config:
    """Parsed configuration. `raw` keeps the merged TOML for less-used sections."""

    paths: Paths
    raw: dict[str, Any]

    def section(self, name: str) -> dict[str, Any]:
        value = self.raw.get(name, {})
        if not isinstance(value, dict):
            raise ConfigError(f"[{name}] must be a table")
        return value

    def model(self, role: str) -> ModelSpec:
        """Resolve `[models.<role>]` into a ModelSpec (host URL, prefixes, options)."""
        if role not in MODEL_ROLES:
            raise ConfigError(f"unknown model role {role!r}; expected one of {MODEL_ROLES}")
        table = self.section("models").get(role)
        if not isinstance(table, dict) or not table.get("name"):
            raise ConfigError(f"[models.{role}] is missing or has no `name`")

        backend = str(table.get("backend", "ollama"))
        host_key = str(table.get("host", ""))
        host_url = ""
        if backend == "ollama":
            host_url = str(self.section("hosts").get(host_key, "")).rstrip("/")
            if not host_url:
                raise ConfigError(
                    f"[models.{role}] uses host {host_key!r}, but [hosts].{host_key} is empty. "
                    f"Set it in config.local.toml, e.g. {host_key} = \"http://10.0.0.50:11434\"."
                )

        name = str(table["name"])
        profile = _embedding_profile(self.section("embedding_profiles"), name)
        return ModelSpec(
            role=role,
            backend=backend,
            name=name,
            host_key=host_key,
            host_url=host_url,
            options=dict(table.get("options", {})),
            think=table.get("think"),
            batch_size=int(table.get("batch_size", 32)),
            query_prefix=str(table.get("query_prefix", profile.get("query_prefix", ""))),
            document_prefix=str(table.get("document_prefix", profile.get("document_prefix", ""))),
        )

    def with_overrides(self, overrides: dict[str, Any]) -> Config:
        """A copy with `overrides` deep-merged in (used by experiments and tests)."""
        merged = _deep_merge(self.raw, overrides)
        return Config(paths=_build_paths(merged, self.paths.root), raw=merged)


def _embedding_profile(profiles: dict[str, Any], model_name: str) -> dict[str, Any]:
    """Find prefixes for a model: exact name first, then the name without its ':tag'."""
    for key in (model_name, model_name.split(":", 1)[0]):
        profile = profiles.get(key)
        if isinstance(profile, dict):
            return profile
    return {}


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _build_paths(raw: dict[str, Any], root: Path) -> Paths:
    p = raw.get("paths", {})

    def resolve(value: str) -> Path:
        path = Path(os.path.expanduser(value))
        return path if path.is_absolute() else root / path

    return Paths(
        root=root,
        data_dir=resolve(p.get("data_dir", "data")),
        chat_db=resolve(p.get("chat_db", "~/Library/Messages/chat.db")),
        addressbook_dir=resolve(p.get("addressbook_dir", "~/Library/Application Support/AddressBook")),
        contacts_override=resolve(p.get("contacts_override", "contacts.local.json")),
        attachments_home=resolve(p.get("attachments_home", "~")),
    )


def load_config(
    root: Path | None = None,
    overrides: dict[str, Any] | None = None,
    *,
    use_local: bool = True,
) -> Config:
    """Load config.toml (+ config.local.toml) from `root`, then apply `overrides`."""
    root = root or Path(os.environ.get("IMRAG_ROOT", REPO_ROOT))
    base_file = root / "config.toml"
    if not base_file.exists():
        raise ConfigError(f"config.toml not found in {root}")
    raw = tomllib.loads(base_file.read_text())

    local_file = root / "config.local.toml"
    if use_local and local_file.exists():
        raw = _deep_merge(raw, tomllib.loads(local_file.read_text()))
    if overrides:
        raw = _deep_merge(raw, overrides)
    return Config(paths=_build_paths(raw, root), raw=raw)
