"""Command-line entry point: `imrag <command>`.

Most commands print aggregates only (counts, rates, timings). The ones that
show message text say so in their help — `search --show-text`, `ask`,
`eval label`, `eval add`, `summarize show`, `captions show` — and are meant to be run by you,
in your own terminal. On real data they refuse to run in a shell started by
Claude (see `inside_claude`), because that output would reach a cloud model.

`--synthetic` switches the whole tool to the generated fixture under
data/synthetic/, so real and synthetic data never share a database.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime
from typing import Any

from imrag.config import MODEL_ROLES, Config, ConfigError, load_config
from imrag.log import setup_logging

Handler = Callable[[Config, argparse.Namespace], int]


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _progress(label: str) -> Callable[[int, int], None]:
    def report(done: int, total: int) -> None:
        print(f"\r{label}: {done}/{total}", end="" if done < total else "\n", file=sys.stderr, flush=True)

    return report


def parse_overrides(pairs: list[str]) -> dict[str, Any]:
    """Turn `--set models.answer.name=gemma4:12b` into {"models": {"answer": {"name": "gemma4:12b"}}}.

    Values are read as JSON when possible (numbers, true/false, lists), else as plain strings.
    """
    overrides: dict[str, Any] = {}
    for pair in pairs:
        key, separator, raw = pair.partition("=")
        if not separator or not key.strip():
            raise ConfigError(f"--set expects key=value, got {pair!r}")
        try:
            value: Any = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = overrides
        *parents, leaf = key.strip().split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    return overrides


def synthetic_overrides(cfg: Config) -> dict[str, Any]:
    """Path overrides that point the tool at the synthetic fixture."""
    root = cfg.paths.data_dir / "synthetic"
    return {
        "paths": {
            "data_dir": str(root),
            "chat_db": str(root / "source" / "chat.db"),
            "addressbook_dir": str(root / "source" / "AddressBook"),
            "contacts_override": str(root / "source" / "contacts.local.json"),
            "attachments_home": str(root / "source" / "home"),
        }
    }


# ---------------------------------------------------------------------------
# Data commands
# ---------------------------------------------------------------------------
def cmd_fixture(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.dataset import eval_set_path
    from imrag.fixture import build_fixture

    result = build_fixture(cfg.paths.chat_db.parent, seed=args.seed, scale=args.scale)
    target = eval_set_path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(result.eval_path, target)  # the fixture's ground truth becomes the eval set
    _print_json({"fixture": str(result.root), "eval_set": str(target), **result.manifest})
    return 0


def cmd_ingest(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.ingest.pipeline import run_ingest
    from imrag.ingest.snapshot import ChatDbAccessError

    try:
        stats = run_ingest(cfg, full=args.full, prune_missing=args.prune)
    except ChatDbAccessError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    _print_json(stats)
    return 0


def cmd_status(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.db import open_app_db
    from imrag.eval.dataset import describe
    from imrag.ingest.pipeline import summarize

    if not cfg.paths.app_db.exists():
        print(f"No database yet at {cfg.paths.app_db}. Run `imrag ingest` first.")
        return 1
    conn = open_app_db(cfg.paths.app_db)
    try:
        indexes = sorted(p.name for p in cfg.paths.index_dir.glob("*.db")) if cfg.paths.index_dir.exists() else []
        _print_json({
            "app_db": str(cfg.paths.app_db),
            "totals": summarize(conn),
            "indexes": indexes,
            "eval_set": describe(_items_with_reviews(cfg)),
        })
    finally:
        conn.close()
    return 0


def cmd_models(cfg: Config, args: argparse.Namespace) -> int:
    """What is installed on each configured host, and whether each role's model is there."""
    from imrag.llm import LLMError
    from imrag.llm.registry import ollama_client

    hosts: dict[str, Any] = {}
    installed: dict[str, set[str]] = {}
    for key, url in cfg.section("hosts").items():
        if not url:
            hosts[key] = {"url": "", "status": "not configured"}
            continue
        try:
            client = ollama_client(cfg, str(url))
            version = client.version()
            models = client.list_models()
        except LLMError as exc:
            hosts[key] = {"url": url, "status": f"unreachable ({type(exc).__name__})"}
            continue
        installed[key] = {str(m.get("name")) for m in models}
        hosts[key] = {
            "url": url, "status": "up", "ollama_version": version,
            "models": [
                {
                    "name": m.get("name"),
                    "size_gb": round(int(m.get("size", 0)) / 1e9, 1),
                    "params": (m.get("details") or {}).get("parameter_size"),
                    "quant": (m.get("details") or {}).get("quantization_level"),
                }
                for m in sorted(models, key=lambda m: str(m.get("name")))
            ],
        }
    roles: dict[str, dict[str, Any]] = {}
    for role in MODEL_ROLES:
        try:
            spec = cfg.model(role)
        except ConfigError as exc:
            roles[role] = {"error": str(exc)}
            continue
        if spec.backend != "ollama":
            roles[role] = {"model": spec.name, "host": spec.backend, "installed": None}
            continue
        names = installed.get(spec.host_key)
        present = None if names is None else (spec.name in names or f"{spec.name}:latest" in names)
        roles[role] = {"model": spec.name, "host": spec.host_key, "installed": present}
        if role == "captioner" and present:
            # Only a vision model can caption photos; Ollama lists that as a capability.
            try:
                vision = "vision" in ollama_client(cfg, spec.host_url).capabilities(spec.name)
            except LLMError:
                vision = None
            roles[role]["vision"] = vision
            if vision is False:
                roles[role]["installed"] = False
    _print_json({"hosts": hosts, "roles": roles})
    if args.check:
        # Every role must have its model installed on a reachable host (fake backends are fine).
        problems = [
            f"{role}: {info.get('error') or info['model'] + (' is not a vision model' if info.get('vision') is False else ' not available on ' + info['host'])}"
            for role, info in roles.items()
            if "error" in info or info["installed"] is False or (info["installed"] is None and info["host"] != "fake")
        ]
        if problems:
            print("Not ready:\n  " + "\n  ".join(problems), file=sys.stderr)
            return 3
    return 0


def cmd_index(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.index import build_index

    _print_json(build_index(cfg, rebuild=args.rebuild, progress=_progress("embedding")))
    return 0


# ---------------------------------------------------------------------------
# Query commands
# ---------------------------------------------------------------------------
def cmd_search(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.retrieval import RagEngine

    engine = RagEngine.open(cfg)
    try:
        result = engine.search(args.question, top_k=args.k)
        print(f"filters: {list(result.parsed.notes) or 'none'}   keyword matches: {result.keyword_matches}   "
              f"best cosine: {result.best_vector_score}")
        for rank, hit in enumerate(result.hits, start=1):
            start = datetime.fromtimestamp(hit.chunk.start_ts, engine.tz).strftime("%Y-%m-%d %H:%M")
            print(f"{rank:2d}. chunk {hit.chunk.chunk_id}  conv {hit.chunk.conv_id}  {start}  "
                  f"messages={hit.chunk.n_messages}  score={hit.score:.4f}  "
                  f"{hit.ranks or {k: round(v, 3) for k, v in hit.parts.items()}}")
            if args.show_text:
                print("    " + hit.chunk.text.replace("\n", "\n    "))
    finally:
        engine.close()
    return 0


def cmd_ask(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.retrieval import RagEngine

    engine = RagEngine.open(cfg)
    try:
        answer = engine.ask(args.question)
    finally:
        engine.close()
    print(answer.text)
    for citation in answer.citations:
        print(f"  - {citation.when}  {citation.conversation}  {citation.sender}: {citation.text}")
    if answer.status == "answered_uncited":
        print("  (the model gave no valid citation for this answer — treat it with caution)")
    return 0


# ---------------------------------------------------------------------------
# Eval commands
# ---------------------------------------------------------------------------
def _items_with_reviews(cfg: Config) -> list[Any]:
    from imrag.eval.dataset import (
        attach_reviews,
        eval_set_path,
        load_items,
        load_reviews,
        reviews_path,
    )

    items = load_items(eval_set_path(cfg))
    attach_reviews(items, load_reviews(reviews_path(cfg)))
    return items


def cmd_eval_stats(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.dataset import describe, eval_set_path

    _print_json({"eval_set": str(eval_set_path(cfg)), **describe(_items_with_reviews(cfg))})
    return 0


def cmd_eval_propose(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.propose import propose_candidates
    from imrag.llm import make_generator
    from imrag.retrieval import RagEngine
    from imrag.retrieval.answer import index_caption_source

    engine = RagEngine.open(cfg)
    try:
        if args.media and not index_caption_source(engine.store):
            print("--media needs an index built with media readings: add --set chunking.captions=true "
                  "(and run `imrag index` with the same settings first).", file=sys.stderr)
            return 2
        stats = propose_candidates(
            cfg, engine, make_generator(cfg, "proposer"), n_chunks=args.chunks, per_chunk=args.per_chunk,
            seed=args.seed, media=args.media,
        )
    finally:
        engine.close()
    _print_json(asdict(stats))
    return 0


def cmd_eval_label(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.dataset import eval_set_path
    from imrag.eval.label import label_candidates
    from imrag.retrieval import RagEngine

    engine = RagEngine.open(cfg)
    try:
        _print_json(label_candidates(eval_set_path(cfg), engine))
    finally:
        engine.close()
    return 0


def cmd_eval_add(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.dataset import eval_set_path
    from imrag.eval.label import add_question
    from imrag.retrieval import RagEngine

    engine = RagEngine.open(cfg)
    try:
        item = add_question(
            eval_set_path(cfg), engine, test_fraction=float(cfg.section("eval").get("test_fraction", 0.3))
        )
    finally:
        engine.close()
    print("saved" if item else "cancelled")
    return 0


def _eval_items(cfg: Config, split: str, include_candidates: bool, auto_reviewed: bool = False) -> list[Any]:
    from imrag.eval.dataset import (
        attach_reviews,
        eval_set_path,
        load_items,
        load_reviews,
        reviews_path,
        select,
    )

    items = load_items(eval_set_path(cfg))
    attach_reviews(items, load_reviews(reviews_path(cfg)))
    items = select(items, split, include_candidates=include_candidates, auto_reviewed=auto_reviewed)
    if not items:
        raise ConfigError(
            f"no matching questions in the {split} split of {eval_set_path(cfg)}. "
            "Run `imrag eval propose`, then `imrag eval review` or `imrag eval label`."
        )
    return items


def cmd_eval_review(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.review import review_candidates
    from imrag.llm import make_generator
    from imrag.retrieval import RagEngine

    engine = RagEngine.open(cfg)
    try:
        stats = review_candidates(cfg, engine, make_generator(cfg, "reviewer"), limit=args.limit, redo=args.redo,
                                  labeled=args.labeled)
    finally:
        engine.close()
    _print_json(asdict(stats))
    return 0


def cmd_eval_jury(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.dataset import eval_set_path, load_items
    from imrag.eval.jury import DEFAULT_JUDGES, calibrate, run_jury
    from imrag.llm import make_generator
    from imrag.retrieval import RagEngine

    names = list(cfg.section("eval").get("jury", DEFAULT_JUDGES))
    judges = [make_generator(cfg, "reviewer", name) for name in names]
    engine = RagEngine.open(cfg)
    try:
        if args.calibrate:
            report = calibrate(engine, judges, load_items(eval_set_path(cfg)), args.calibrate, seed=args.seed)
            out = cfg.paths.data_dir / "reports" / "jury_calibration.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(report, indent=2))
            _print_json(report)
        else:
            _print_json(asdict(run_jury(cfg, engine, judges, limit=args.limit, redo=args.redo, labeled=args.labeled)))
    finally:
        engine.close()
    return 0


def cmd_eval_run(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.run import run_eval
    from imrag.llm import make_generator
    from imrag.retrieval import RagEngine

    items = _eval_items(cfg, args.split, args.include_candidates, args.auto_reviewed)
    if args.limit:
        # A fixed random sample, so a limited run covers every question type and is repeatable.
        import random

        random.Random(0).shuffle(items)
        items = items[: args.limit]
    engine = RagEngine.open(cfg)
    try:
        report = run_eval(
            cfg, engine, items, split=args.split, name=args.name, answers=args.answers,
            judge=make_generator(cfg, "judge") if args.answers else None,
            progress=_progress("answering") if args.answers else None,
        )
    finally:
        engine.close()
    # Per-question records stay in the saved file; the terminal gets the summary.
    summary = {k: v for k, v in report.items() if k not in ("retrieval", "answers")}
    summary["retrieval"] = {k: v for k, v in report["retrieval"].items() if k != "records"}
    if "answers" in report:
        summary["answers"] = {k: v for k, v in report["answers"].items() if k != "records"}
    _print_json(summary)
    return 0


def cmd_eval_experiment(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.experiments import EXPERIMENTS, embedding_variants, run_experiment

    if args.name == "embedding":
        if not args.models:
            raise ConfigError("`eval experiment embedding` needs --models name1,name2,...")
        variants = embedding_variants([m.strip() for m in args.models.split(",") if m.strip()])
    elif args.name in EXPERIMENTS:
        variants = EXPERIMENTS[args.name]
    else:
        raise ConfigError(f"unknown experiment {args.name!r}; choose from {sorted([*EXPERIMENTS, 'embedding'])}")
    items = _eval_items(cfg, "dev", args.include_candidates, args.auto_reviewed)  # never the test split
    if args.kind:
        items = [item for item in items if item.kind == args.kind]
        if not items:
            raise ConfigError(f"no dev questions of kind {args.kind!r}")
    report = run_experiment(cfg, args.name, variants, items)
    print(f"{report['experiment']} — {report['trust']} — n={report['n_questions']} (dev split)\n")
    print(report["table"])
    print(f"\nsaved: {report['saved_to']}")
    return 0


# ---------------------------------------------------------------------------
# Summarization commands
# ---------------------------------------------------------------------------
def _summary_queue(cfg: Config) -> tuple[Any, Any]:
    from imrag.db import open_app_db
    from imrag.llm import make_generator
    from imrag.llm.registry import ollama_client
    from imrag.summarize.queue import SummaryQueue

    spec = cfg.model("summarizer")
    conn = open_app_db(cfg.paths.app_db)
    host_is_up = ollama_client(cfg, spec.host_url).is_up if spec.backend == "ollama" else None
    return SummaryQueue(cfg, conn, make_generator(cfg, "summarizer"), host_is_up=host_is_up), conn


def cmd_summarize_plan(cfg: Config, args: argparse.Namespace) -> int:
    queue, conn = _summary_queue(cfg)
    try:
        _print_json({"plan": queue.plan_leaves(), **queue.status()})
    finally:
        conn.close()
    return 0


def cmd_summarize_run(cfg: Config, args: argparse.Namespace) -> int:
    queue, conn = _summary_queue(cfg)
    try:
        if args.retry_failed:
            print(f"re-queued {queue.retry_failed()} failed job(s)", file=sys.stderr)
        result = queue.run(
            limit=args.limit or None,
            order="random" if args.sample else "recent",
            max_wait_s=0 if args.no_wait else None,
            progress=_progress("summarizing"),
        )
    finally:
        conn.close()
    _print_json(result)
    return 3 if result["stopped"].startswith("paused") else 0


def cmd_summarize_status(cfg: Config, args: argparse.Namespace) -> int:
    queue, conn = _summary_queue(cfg)
    try:
        _print_json(queue.status())
    finally:
        conn.close()
    return 0


def cmd_summarize_check(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.eval.dataset import eval_set_path, load_items

    queue, conn = _summary_queue(cfg)
    try:
        report = queue.quality_report()
        # Approved eval questions double as a list of facts a good summary should mention.
        facts = [
            (item.evidence_guids, item.must_include)
            for item in load_items(eval_set_path(cfg))
            if item.status == "approved" and item.answerable and item.kind != "keyword"
        ]
        report.update(queue.fact_coverage(facts))
        if not args.topics:
            # Which topics dominate someone's messages is personal; show it only when asked.
            report.pop("topics", None)
            report.pop("tones", None)
        _print_json(report)
    finally:
        conn.close()
    return 0


def cmd_summarize_show(cfg: Config, args: argparse.Namespace) -> int:
    queue, conn = _summary_queue(cfg)
    try:
        rows = conn.execute(
            "SELECT c.title, j.kind, j.period, s.output FROM summary_jobs j "
            "JOIN summaries s ON s.cache_key = j.result_key JOIN conversations c USING (conv_id) "
            "WHERE j.status = 'done' AND j.kind = ? ORDER BY RANDOM() LIMIT ?",
            (args.kind, args.n),
        ).fetchall()
        for title, kind, period, output in rows:
            print(f"\n=== {title} — {period or 'whole conversation'} ({kind}) ===")
            print(json.dumps(json.loads(output), indent=2, ensure_ascii=False))
    finally:
        conn.close()
    return 0


# ---------------------------------------------------------------------------
# Caption commands
# ---------------------------------------------------------------------------
def _caption_queue(cfg: Config) -> tuple[Any, Any]:
    from imrag.captions import CaptionQueue
    from imrag.db import open_app_db
    from imrag.llm import make_generator
    from imrag.llm.registry import ollama_client

    spec = cfg.model("captioner")
    conn = open_app_db(cfg.paths.app_db)
    host_is_up = ollama_client(cfg, spec.host_url).is_up if spec.backend == "ollama" else None
    return CaptionQueue(cfg, conn, make_generator(cfg, "captioner"), host_is_up=host_is_up), conn


def cmd_captions_run(cfg: Config, args: argparse.Namespace) -> int:
    if args.video_sound:
        cfg = cfg.with_overrides({"captions": {"video_sound": True}})
    queue, conn = _caption_queue(cfg)
    try:
        if args.retry_failed:
            print(f"re-queued {queue.retry_failed()} failed photo(s)", file=sys.stderr)
        # Said first, so a log shows within seconds whether the run is the size you expected.
        plan = queue.plan()
        print(f"plan for {'|'.join(queue.reader)}: {queue.status()['jobs'].get('pending', 0)} to read "
              f"({plan['new']} new, {plan['requeued']} back on disk, {plan['skipped']} not on this Mac)",
              file=sys.stderr, flush=True)
        result = queue.run(
            limit=args.limit or None,
            max_wait_s=0 if args.no_wait else None,
            progress=_progress("captioning"),
        )
    finally:
        conn.close()
    _print_json(result)
    return 3 if result["stopped"].startswith("paused") else 0


def cmd_captions_check(cfg: Config, args: argparse.Namespace) -> int:
    if args.video_sound:
        cfg = cfg.with_overrides({"captions": {"video_sound": True}})
    from imrag.captions.queue import score_against_truth

    queue, conn = _caption_queue(cfg)
    try:
        report = {"plan": queue.plan(), **queue.status()}
        # The synthetic fixture knows what is in each picture; real data has no such file.
        truth_path = cfg.paths.chat_db.parent / "photo_truth.json"
        if args.synthetic and truth_path.exists():
            truth = json.loads(truth_path.read_text())
            report["against_truth"] = score_against_truth(conn, truth, queue.model, queue.settings.prompt_version)
        _print_json(report)
    finally:
        conn.close()
    return 0


def cmd_captions_show(cfg: Config, args: argparse.Namespace) -> int:
    queue, conn = _caption_queue(cfg)
    try:
        rows = conn.execute(
            "SELECT co.title, m.ts, a.transfer_name, c.caption FROM caption_jobs j "
            "JOIN captions c ON c.cache_key = j.result_key JOIN attachments a USING (att_id) "
            "JOIN messages m ON m.guid = a.msg_guid LEFT JOIN conversations co ON co.conv_id = m.conv_id "
            "WHERE j.status = 'done' AND j.model = ? AND j.prompt_version = ? ORDER BY RANDOM() LIMIT ?",
            (*queue.reader, args.n),
        ).fetchall()
        for title, ts, name, caption in rows:
            day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
            print(f"\n=== {title or 'unknown chat'} — {day} — {name or 'photo'} ===\n{caption}")
    finally:
        conn.close()
    return 0


# ---------------------------------------------------------------------------
# Dashboard commands
# ---------------------------------------------------------------------------
def cmd_dashboard_build(cfg: Config, args: argparse.Namespace) -> int:
    from imrag.dashboard.build import build_dashboard

    _print_json(build_dashboard(cfg))
    return 0


def cmd_refresh(cfg: Config, args: argparse.Namespace) -> int:
    """The routine update: ingest new messages, update the index, summaries and dashboard tables."""
    from imrag.dashboard.build import build_dashboard
    from imrag.index import build_index
    from imrag.ingest.pipeline import run_ingest

    report: dict[str, Any] = {}
    ingest = run_ingest(cfg)
    report["ingest"] = ingest["run"]
    index = build_index(cfg, progress=_progress("embedding"))
    report["index"] = {key: index[key] for key in ("index_id", "chunk_changes", "embedded", "chunks")}
    if not args.skip_summaries:
        queue, conn = _summary_queue(cfg)
        try:
            # Do not block a routine refresh on a sleeping GPU box; the queue resumes next time.
            run = queue.run(max_wait_s=0, progress=_progress("summarizing"))
        finally:
            conn.close()
        report["summaries"] = {key: run[key] for key in ("stopped", "processed", "jobs")}
    dashboard = build_dashboard(cfg)
    report["dashboard"] = {"seconds": dashboard["seconds"], "totals": dashboard["totals"]}
    _print_json(report)
    return 0


def cmd_serve(cfg: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from imrag.dashboard.api import create_app

    api = cfg.section("api")
    host, port = str(api.get("host", "127.0.0.1")), int(args.port or api.get("port", 8765))
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError(f"[api].host = {host!r}: the API only serves this machine (use 127.0.0.1)")
    print(f"imrag API on http://{host}:{port}  (docs: http://{host}:{port}/docs)", file=sys.stderr)
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning", access_log=False)
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="imrag", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--synthetic", action="store_true",
                        help="operate on the synthetic fixture (data/synthetic/) instead of real data")
    parser.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE",
                        help="override a config value for this run, e.g. --set models.answer.name=gemma4:12b")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fixture", help="generate the synthetic chat.db and its eval set (implies --synthetic)")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--scale", type=float, default=4.0, help="amount of small talk around the facts")
    p.set_defaults(handler=cmd_fixture, synthetic=True)

    p = sub.add_parser("ingest", help="read chat.db (read-only) into data/app.db; incremental by default")
    p.add_argument("--full", action="store_true", help="re-read every row instead of only new ones")
    p.add_argument("--prune", action="store_true", help="also delete messages that no longer exist in chat.db")
    p.set_defaults(handler=cmd_ingest)

    p = sub.add_parser("status", help="aggregate counts: messages, indexes, eval set")
    p.set_defaults(handler=cmd_status)

    p = sub.add_parser("models", help="list models on each Ollama host and check every configured role")
    p.add_argument("--check", action="store_true",
                   help="exit with status 3 unless every role's model is installed on a reachable host")
    p.set_defaults(handler=cmd_models)

    p = sub.add_parser("index", help="chunk and embed with the current config (incremental, resumable)")
    p.add_argument("--rebuild", action="store_true", help="delete this config's index and build it from scratch")
    p.set_defaults(handler=cmd_index)

    p = sub.add_parser("search", help="show what retrieval returns for a question (ids and scores)")
    p.add_argument("question")
    p.add_argument("-k", type=int, default=None)
    p.add_argument("--show-text", action="store_true", help="also print chunk text (SHOWS MESSAGE CONTENT)")
    p.set_defaults(handler=cmd_search)

    p = sub.add_parser("ask", help="answer a question with citations (SHOWS MESSAGE CONTENT)")
    p.add_argument("question")
    p.set_defaults(handler=cmd_ask)

    ev = sub.add_parser("eval", help="eval set and experiments").add_subparsers(dest="eval_command", required=True)
    p = ev.add_parser("stats", help="how many questions are approved / candidate / rejected")
    p.set_defaults(handler=cmd_eval_stats)

    p = ev.add_parser("propose", help="have the local proposer model draft questions from sampled chunks")
    p.add_argument("--chunks", type=int, default=40, help="number of chunks to sample")
    p.add_argument("--per-chunk", type=int, default=2)
    p.add_argument("--media", action="store_true",
                   help="questions whose answer is in a photo, video or voice message (needs media readings in the index)")
    p.add_argument("--seed", type=int, default=None)
    p.set_defaults(handler=cmd_eval_propose)

    p = ev.add_parser("review", help="a second local model checks unlabeled candidates (prints counts only)")
    p.add_argument("--limit", type=int, default=None, help="review at most this many questions this run")
    p.add_argument("--redo", action="store_true", help="review again even where a current verdict exists")
    p.add_argument("--labeled", action="store_true",
                   help="also review questions you labeled, to measure agreement (changes no selection)")
    p.set_defaults(handler=cmd_eval_review)

    p = ev.add_parser("jury", help="mechanical checks plus a jury of local models review candidates (counts only)")
    p.add_argument("--limit", type=int, default=None, help="review at most this many questions this run")
    p.add_argument("--redo", action="store_true", help="review again even where a current jury verdict exists")
    p.add_argument("--labeled", action="store_true", help="also review questions you labeled, to measure agreement")
    p.add_argument("--calibrate", type=int, default=0, metavar="N",
                   help="instead: score the jury on N good synthetic questions and N broken copies (use --synthetic)")
    p.add_argument("--seed", type=int, default=0)
    p.set_defaults(handler=cmd_eval_jury)

    p = ev.add_parser("label", help="approve / edit / reject candidates (SHOWS MESSAGE CONTENT)")
    p.set_defaults(handler=cmd_eval_label)

    p = ev.add_parser("add", help="write your own question and mark its evidence (SHOWS MESSAGE CONTENT)")
    p.set_defaults(handler=cmd_eval_add)

    p = ev.add_parser("run", help="score the current config (retrieval; add --answers for end-to-end)")
    p.add_argument("--split", choices=["dev", "test", "all"], default="dev",
                   help="dev by default; test is held out for final confirmation and every use is logged")
    p.add_argument("--answers", action="store_true", help="also generate and grade answers (slow)")
    p.add_argument("--include-candidates", action="store_true",
                   help="include unreviewed candidates; results are marked PROVISIONAL")
    p.add_argument("--auto-reviewed", action="store_true",
                   help="include candidates the local reviewer passed; results are marked AUTO-REVIEWED")
    p.add_argument("--limit", type=int, default=0, help="score a fixed random sample of this many questions")
    p.add_argument("--name", default="run")
    p.set_defaults(handler=cmd_eval_run)

    p = ev.add_parser("experiment", help="compare variants on the dev split, one at a time")
    p.add_argument("name", help="chunking | chunking_short | chunking_small | fusion | fusion_weights | filter_boost | rerank | header | "
                        "embedding | embedding_extra | captions")
    p.add_argument("--models", default="", help="for `embedding`: comma-separated embedding model names")
    p.add_argument("--kind", default="", help="only questions of this kind, e.g. photo")
    p.add_argument("--include-candidates", action="store_true")
    p.add_argument("--auto-reviewed", action="store_true")
    p.set_defaults(handler=cmd_eval_experiment)
    sm = sub.add_parser("summarize", help="the summarization queue").add_subparsers(
        dest="summarize_command", required=True
    )
    p = sm.add_parser("plan", help="sync the queue with app.db and show what is pending (no model calls)")
    p.set_defaults(handler=cmd_summarize_plan)

    p = sm.add_parser("run", help="work through the queue (resumable; waits if the model host is asleep)")
    p.add_argument("--limit", type=int, default=0, help="stop after this many model calls (for a sample run)")
    p.add_argument("--sample", action="store_true", help="take jobs in random order instead of newest first")
    p.add_argument("--no-wait", action="store_true", help="exit instead of waiting when the host is unreachable")
    p.add_argument("--retry-failed", action="store_true", help="put failed jobs back in the queue first")
    p.set_defaults(handler=cmd_summarize_run)

    p = sm.add_parser("status", help="queue counts, measured speed and time estimate")
    p.set_defaults(handler=cmd_summarize_status)

    p = sm.add_parser("check", help="automatic quality checks on finished summaries (numbers only)")
    p.add_argument("--topics", action="store_true",
                   help="also show how often each topic and tone was assigned (derived from message content)")
    p.set_defaults(handler=cmd_summarize_check)

    p = sm.add_parser("show", help="print a few finished summaries (SHOWS MESSAGE-DERIVED CONTENT)")
    p.add_argument("--kind", choices=["month", "contact", "thread"], default="month")
    p.add_argument("-n", type=int, default=3)
    p.set_defaults(handler=cmd_summarize_show)
    cp = sub.add_parser("captions", help="photos, videos and voice messages read by local models").add_subparsers(
        dest="captions_command", required=True
    )
    p = cp.add_parser("run", help="caption photos on this Mac (resumable; waits if the model host is asleep)")
    p.add_argument("--limit", type=int, default=0, help="stop after this many model calls (for a sample run)")
    p.add_argument("--no-wait", action="store_true", help="exit instead of waiting when the host is unreachable")
    p.add_argument("--retry-failed", action="store_true", help="put failed photos back in the queue first")
    p.add_argument("--video-sound", action="store_true",
                   help="the sound pass: transcribe what people say in videos (its own reading, 'sound-v1')")
    p.set_defaults(handler=cmd_captions_run)

    p = cp.add_parser("check", help="queue counts, failures, caption lengths and speed (numbers only)")
    p.add_argument("--video-sound", action="store_true",
                   help="the sound pass: transcribe what people say in videos (its own reading, 'sound-v1')")
    p.set_defaults(handler=cmd_captions_check)

    p = cp.add_parser("show", help="print a few captions (SHOWS MESSAGE-DERIVED CONTENT)")
    p.add_argument("-n", type=int, default=5)
    p.set_defaults(handler=cmd_captions_show)

    dash = sub.add_parser("dashboard", help="dashboard data layer").add_subparsers(
        dest="dashboard_command", required=True
    )
    p = dash.add_parser("build", help="precompute the dashboard tables (no model needed; takes seconds)")
    p.set_defaults(handler=cmd_dashboard_build)

    p = sub.add_parser("refresh", help="ingest + index + summarize + dashboard build, in order")
    p.add_argument("--skip-summaries", action="store_true", help="leave the summarization queue alone")
    p.set_defaults(handler=cmd_refresh)

    p = sub.add_parser("serve", help="run the local read-only API on 127.0.0.1")
    p.add_argument("--port", type=int, default=0)
    p.set_defaults(handler=cmd_serve)
    return parser


def inside_claude() -> bool:
    """True when running in a shell started by Claude (its chat, `!` commands or its terminal panel).

    Whatever such a shell prints is sent to a cloud model, so real message text must not be shown there.
    """
    if os.environ.get("CLAUDECODE"):
        return True
    bundle = os.environ.get("__CFBundleIdentifier", "").lower()  # noqa: SIM112 (macOS spells it this way)
    return "anthropic" in bundle or "claude" in bundle


def shows_message_text(args: argparse.Namespace) -> bool:
    handler = getattr(args, "handler", None)
    if handler in (cmd_ask, cmd_eval_label, cmd_eval_add, cmd_summarize_show, cmd_captions_show):
        return True
    return handler is cmd_search and bool(getattr(args, "show_text", False))


def main(argv: list[str] | None = None) -> int:
    from imrag.index import IndexMismatch
    from imrag.llm import HostUnavailable, LLMError, ModelMissing, PrivacyGuardError

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.synthetic and shows_message_text(args) and inside_claude():
        print("Refused for privacy: this command shows real message text, and this shell belongs to Claude,\n"
              "so its output would be sent to a cloud model. Run it in the macOS Terminal app instead\n"
              "(or add --synthetic to try it on the generated data).", file=sys.stderr)
        return 2
    try:
        cfg = load_config()
        if args.synthetic:
            cfg = cfg.with_overrides(synthetic_overrides(cfg))
        if args.overrides:
            cfg = cfg.with_overrides(parse_overrides(args.overrides))
        setup_logging(cfg.paths.log_dir, verbose=args.verbose)
        handler: Handler = args.handler
        return handler(cfg, args)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except PrivacyGuardError as exc:
        print(f"Refused for privacy: {exc}", file=sys.stderr)
        return 2
    except HostUnavailable as exc:
        print(f"{exc}\nIs the machine awake and Ollama running? Progress so far is saved; "
              "re-run the same command to continue.", file=sys.stderr)
        return 3
    except ModelMissing as exc:
        print(f"{exc}\nRun `imrag models` to see what is installed, or change the model in config.", file=sys.stderr)
        return 3
    except LLMError as exc:
        print(f"Model error: {exc}", file=sys.stderr)
        return 3
    except (IndexMismatch, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
