# Working in this repo

> This is the instruction file the AI coding assistant (Claude Code) worked from while building the project, lightly edited for publication: my name and references to private working notes (a progress log and an open-questions file) are left out. "The owner" is me.

A fully local RAG and analytics system over the owner's own iMessage history. Python package `imrag` under `src/`.

**Start every session by reading the progress log** (what is done, what is running, the exact next steps), then the open questions and [DECISIONS.md](DECISIONS.md) (choices and the measurements behind them).

## Hard constraints (from the owner; they do not change)

- **Fully local.** No message content, embeddings or summaries go to any cloud API, ever. Models run only through Ollama on this Mac or the LAN. `src/imrag/llm/ollama.py` is the only module allowed to open a network connection, and it refuses non-LAN hosts and Ollama "cloud" models. `tests/test_hygiene.py` enforces this.
- **chat.db is read-only.** It is opened with `mode=ro` and copied; never write to it.
- **No message data in git.** Everything derived from messages lives under `data/` (gitignored). Before every commit, check that nothing under `data/` and no `.db`, `.jsonl`, `.log` or `config.local.toml` is staged.
- **These are other people's messages too.** No telemetry; the app's only outbound calls go to the Ollama host.
- **Do not change the Windows PC's setup without asking.** Pulling Ollama models onto it was approved on 2026-11-16; nothing else was.

## Privacy while you work (you are a cloud model)

Anything you read or print in the session leaves the owner's machine. So:

- **Never print, cat or paste real message text, contact names, phone numbers or emails.** Report aggregates only: counts, rates, timings, error classes, metric tables.
- Do not run the commands that display content on real data: `imrag ask`, `imrag search --show-text`, `imrag eval label`, `imrag eval add`, `imrag summarize show`, `imrag captions show`. Those are for the owner's own terminal. They refuse to run on real data in any shell Claude started (`inside_claude` in `cli.py`); the owner runs them in the macOS Terminal app.
- Do not open `data/eval/questions.jsonl`, `data/app.db` text columns, or summaries with a tool that prints their content. Query counts and shapes instead.
- Never open real photos (`~/Library/Messages/Attachments/`) or print captions; captions are message-derived content. `imrag captions check` prints counts only.
- Topic and tone distributions of real summaries are derived from message content. `imrag summarize check` leaves them out unless `--topics` is passed; do not pass it on real data.
- **Synthetic data is fine to read.** Add `--synthetic` before any command to use the generated dataset under `data/synthetic/`. Develop and debug there.
- If you think you need to see real content, write the request in the open-questions file instead.

## How the owner wants the work done

- Work autonomously in milestones: each one runs, is tested, and is committed with a clear message. Do not ask permission for design choices; log non-obvious ones in DECISIONS.md.
- Anything that needs him goes in the open-questions file; keep working on whatever does not depend on the answer.
- **Retrieval and model choices must be justified by the eval**, not preference. Put the table in DECISIONS.md, and say which eval set it used (SYNTHETIC, PROVISIONAL, LABELED).
- After a milestone, tell him in 3 to 5 lines: what works, what was measured, what is next.
- Avoid complexity that does not pay for itself. Prefer SQLite and standard Python.
- Update the progress log at every milestone so the next session can resume from it alone.
- The dashboard **UI is in scope since 2026-11-18** (the owner asked for it). The spec for it is [HANDOFF.md](HANDOFF.md): the UI talks only to the local API (`imrag serve`) and is developed against `--synthetic` data.

## Commands

```bash
.venv/bin/python -m pytest
```

```bash
.venv/bin/ruff check src tests scripts
```

```bash
.venv/bin/mypy
```

All three must pass before a commit. Tests use fake models and synthetic data: no network, no real messages.

The CLI is `.venv/bin/imrag` (`--help` lists everything; README.md explains the pipeline). Useful ones:

- `imrag models --check`: exits 0 only if every model role is installed on a reachable host. The GPU box is reachable only from the home network. If it is not reachable, do model-free work and tell him which runs are outstanding.
- `imrag --set KEY=VALUE <command>`: override one config value for one run, e.g. `--set models.answer.name=gemma4:12b-it-qat`.
- `imrag eval experiment <name> [--include-candidates]`: compare variants on the dev split; prints a table with confidence intervals.
- `bash scripts/pc_runs.sh`: every outstanding GPU measurement, in order; writes `data/reports/pc_*`.

Run GPU-bound jobs one at a time; run long ones in the background.

**Watch every background chain** (the owner's request, 2026-12-09): arm `bash scripts/watch_chain.sh <the chain's .done file> [budget_min]` with the Monitor tool (re-arm when it expires), and check the first step's size within minutes (`captions run` prints its plan first). On 2026-12-09 a caption step re-read 6,700 photos instead of 100 for 48 minutes before anyone looked. Never run a model-backed command on synthetic data while a PC chain is running: config routes it to the same GPU.

## Gotchas found the hard way

- When writing Python with a file-writing tool, `\ufffc`-style escapes can be turned into the literal invisible character. `tests/test_hygiene.py` catches it; fix with a script that replaces the character with its escape.
- Changing any default under `[chunking.*]` or the embedding model/prefixes in `config.toml` changes the index id, so the next `imrag index` builds a new index from scratch. Do not add a key to the default chunking table casually.
- `from __future__ import annotations` plus a FastAPI dependency type defined inside a function breaks route setup; keep such types at module level (`dashboard/api.py`).
- Experiments never read the test split. `imrag eval run --split test` is for final confirmation only and every use is logged.
