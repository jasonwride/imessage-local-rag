"""Logging with one rule: message content never goes into a log.

Logs hold counts, ids, timings and error classes only. When a parsing problem
really needs an example, pass the text through `redact()` first — it keeps the
*shape* of the text (lengths, punctuation, which characters were letters or
digits) and throws the content away.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(log_dir: Path | None = None, *, verbose: bool = False) -> None:
    """Log to stderr, and to `log_dir/imrag.log` when a directory is given."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / "imrag.log"))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=_FORMAT,
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )
    # httpx logs full request URLs at INFO; keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def redact(text: str | None, *, max_len: int = 60) -> str:
    """Replace letters with 'x' and digits with '9', keeping punctuation and length.

    >>> redact("Call me at 555-0199, ok?")
    'xxxx xx xx 999-9999, xx?'
    """
    if text is None:
        return "<none>"
    out = []
    for ch in text[:max_len]:
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("x")
        else:
            out.append(ch)
    suffix = f"…(+{len(text) - max_len})" if len(text) > max_len else ""
    return "".join(out) + suffix


def describe_error(exc: BaseException) -> str:
    """Error class only — exception messages can embed prompts or message text."""
    return type(exc).__name__
