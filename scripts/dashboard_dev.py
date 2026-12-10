"""Serve the dashboard on a throwaway synthetic dataset, with no model host at all.

For working on the UI (src/imrag/dashboard/static/). It builds the synthetic
dataset in a temp directory with scripted stand-in models (see
scripts/api_examples.py), then runs the same app `imrag serve` runs:

    python scripts/dashboard_dev.py                  # everything populated
    python scripts/dashboard_dev.py --no-summaries   # before the summarizer has run
    python scripts/dashboard_dev.py --host-down      # model host unreachable

Then open http://127.0.0.1:8766. Edits to the static files show on reload.
Nothing here reads real messages.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from api_examples import stand_in_dataset, stand_in_engine

from imrag.config import Config
from imrag.dashboard.api import create_app
from imrag.llm import HostUnavailable
from imrag.llm.base import Vectors
from imrag.retrieval import RagEngine


class UnreachableEmbedder:
    """Behaves like an embedding model whose host is asleep: every call fails."""

    def __init__(self, cfg: Config) -> None:
        self.spec = cfg.model("embedding")

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        raise HostUnavailable("stand-in: the model host is down")

    def embed_query(self, text: str) -> Vectors:
        raise HostUnavailable("stand-in: the model host is down")

    def fingerprint(self) -> str:
        return "fake-256"  # matches the stand-in index, so the engine still opens


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-summaries", action="store_true", help="skip the summarizer (empty summary views)")
    parser.add_argument("--host-down", action="store_true", help="make search and ask fail as if the host is off")
    args = parser.parse_args()

    temp = Path(tempfile.mkdtemp(prefix="imrag-dashboard-dev-"))
    try:
        cfg = stand_in_dataset(temp, summaries=not args.no_summaries)

        def engine(config: Config) -> RagEngine:
            if args.host_down:
                return RagEngine.open(config, embedder=UnreachableEmbedder(config))
            return stand_in_engine(config)

        print(f"Synthetic dashboard on http://127.0.0.1:{args.port}  (Ctrl-C to stop)")
        uvicorn.run(create_app(cfg, engine_factory=engine), host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main()
