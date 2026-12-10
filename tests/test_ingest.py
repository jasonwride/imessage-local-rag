"""Ingestion tests against the synthetic chat.db.

The fixture's manifest says how every row should be classified, so these
tests compare what landed in app.db against that ground truth.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from imrag.config import Config
from imrag.db import connect_readonly, open_app_db
from imrag.fixture import FixtureResult, build_fixture
from imrag.ingest.pipeline import run_ingest, summarize
from imrag.ingest.snapshot import ChatDbAccessError, snapshot_chat_db
from tests.conftest import make_config


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _content_fingerprint(app_db: Path) -> str:
    """Hash of everything ingestion derives, independent of internal row ids."""
    conn = open_app_db(app_db)
    try:
        digest = hashlib.sha256()
        queries = [
            "SELECT m.guid, m.ts, m.kind, m.text, m.text_source, m.is_from_me, m.is_edited, "
            "m.edit_history, m.n_attachments, m.attachment_kinds, m.reply_to_guid, c.conv_key, "
            "p.person_key FROM messages m LEFT JOIN conversations c USING (conv_id) "
            "LEFT JOIN people p ON p.person_id = m.sender_id ORDER BY m.guid",
            "SELECT guid, target_guid, kind, emoji, is_removal, ts FROM reactions ORDER BY guid",
            "SELECT msg_guid, kind, mime_type, transfer_name, filename, transfer_state, on_disk, file_bytes "
            "FROM attachments ORDER BY msg_guid, att_id",
            "SELECT conv_key, kind, title FROM conversations ORDER BY conv_key",
        ]
        for sql in queries:
            for row in conn.execute(sql):
                digest.update(repr(tuple(row)).encode())
        return digest.hexdigest()
    finally:
        conn.close()


def _prefixed(counts: dict[str, int], prefix: str) -> dict[str, int]:
    return {key.removeprefix(prefix): value for key, value in counts.items() if key.startswith(prefix)}


# --- correctness against the manifest ------------------------------------------
def test_every_row_is_classified_as_the_fixture_expects(
    fixture_small: FixtureResult, ingested_template: tuple[Path, dict[str, Any]]
) -> None:
    expected = fixture_small.manifest["expected"]
    stats = ingested_template[1]
    totals, run = stats["totals"], stats["run"]

    assert run["rows_read"] == expected["rows"]
    assert totals["messages"] == expected["messages"]
    assert totals["by_kind"] == _prefixed(expected, "kind:")
    assert totals["by_text_source"] == _prefixed(expected, "source:")
    assert totals["attachments_by_kind"] == _prefixed(expected, "attachment:")
    assert totals["reaction_events"] == expected["reaction_events"]
    assert totals["reaction_removals"] == expected["reaction_removals"]
    assert totals["edited"] == expected["edited"]
    assert totals["edited_with_history"] == expected["edited_with_history"]
    assert totals["unsent"] == expected["kind:unsent"]
    assert totals["inline_replies"] == expected["inline_replies"]
    assert run["skipped_no_chat"] == expected["skip_no_chat"]
    assert run["skipped_recently_deleted"] == expected["skip_deleted"]
    assert run["in_multiple_chats"] == expected["in_multiple_chats"]
    assert totals["no_conversation"] == 0


def test_attachment_files_are_found_or_counted_missing(
    fixture_small: FixtureResult, ingested_template: tuple[Path, dict[str, Any]]
) -> None:
    expected = _prefixed(fixture_small.manifest["expected"], "attachment_file:")
    files = ingested_template[1]["totals"]["attachment_files"]
    counted = {"on_disk": 0, "missing": 0, "no_path": 0}
    for entry in files["by_kind"].values():
        for key in counted:
            counted[key] += entry[key]
    assert counted == {key: expected.get(key, 0) for key in counted}
    assert counted["on_disk"] > 0 and counted["missing"] > 0 and counted["no_path"] > 0
    assert files["hashed"] == 0  # hashes are computed only when a file is first read


def test_resolve_path_expands_home_only(tmp_path: Path) -> None:
    from imrag.ingest.attachments import resolve_path

    assert resolve_path("~/Library/Messages/Attachments/a/b.jpg", tmp_path) == tmp_path / "Library/Messages/Attachments/a/b.jpg"
    assert resolve_path("/var/tmp/x.png", tmp_path) == Path("/var/tmp/x.png")
    assert resolve_path("relative/x.png", tmp_path) is None
    assert resolve_path(None, tmp_path) is None


def test_file_that_appears_later_is_found_and_hash_survives(cfg: Config) -> None:
    """An iCloud-only photo that gets downloaded later is picked up by the next ingest;
    a stored content hash survives re-reads, and is dropped if the file changes size."""
    from imrag.ingest.attachments import resolve_path

    conn = open_app_db(cfg.paths.app_db)
    missing_id, filename = conn.execute(
        "SELECT att_id, filename FROM attachments WHERE on_disk = 0 ORDER BY att_id LIMIT 1"
    ).fetchone()
    present_id, present_name, present_bytes = conn.execute(
        "SELECT att_id, filename, file_bytes FROM attachments WHERE on_disk = 1 ORDER BY att_id LIMIT 1"
    ).fetchone()
    with conn:
        conn.execute("UPDATE attachments SET content_hash = 'abc', hashed_bytes = ? WHERE att_id = ?",
                     (present_bytes, present_id))
    conn.close()

    # Copy the fixture's home so the shared session fixture is not changed.
    import shutil
    home = cfg.paths.data_dir / "home"
    shutil.copytree(cfg.paths.attachments_home, home)
    cfg = cfg.with_overrides({"paths": {"attachments_home": str(home)}})
    path = resolve_path(filename, home)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"downloaded later")

    stats = run_ingest(cfg, full=True)
    assert stats["run"]["attachment_files_hash_cleared"] == 0
    conn = open_app_db(cfg.paths.app_db)
    assert tuple(conn.execute("SELECT on_disk, file_bytes FROM attachments WHERE att_id = ?", (missing_id,)).fetchone()) == (1, 16)
    assert conn.execute("SELECT content_hash FROM attachments WHERE att_id = ?", (present_id,)).fetchone()[0] == "abc"
    conn.close()

    present_path = resolve_path(present_name, home)
    assert present_path is not None
    present_path.write_bytes(present_path.read_bytes() + b"more")
    stats = run_ingest(cfg)
    assert stats["run"]["attachment_files_hash_cleared"] >= 1


def test_tapbacks_are_reactions_not_messages(cfg: Config, fixture_small: FixtureResult) -> None:
    expected = fixture_small.manifest["expected"]
    conn = open_app_db(cfg.paths.app_db)
    # Tapback rows carry text like: Loved "...". None of it may be stored as a message.
    leaked = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE text LIKE 'Loved “%' OR text LIKE 'Liked “%' "
        "OR text LIKE 'Removed a reaction%' OR text LIKE 'Reacted %'"
    ).fetchone()[0]
    assert leaked == 0
    totals = summarize(conn)
    # Each removal cancels exactly one earlier tapback from the same person.
    assert totals["reactions_current"] == expected["reaction_events"] - 2 * expected["reaction_removals"]
    assert totals["reactions_orphan_target"] == 2
    assert conn.execute("SELECT COUNT(*) FROM reactions WHERE kind = 'emoji' AND emoji = '🔥'").fetchone()[0] > 0
    conn.close()


def test_contacts_and_conversation_merging(cfg: Config, fixture_small: FixtureResult) -> None:
    manifest = fixture_small.manifest
    conn = open_app_db(cfg.paths.app_db)
    totals = summarize(conn)
    assert totals["people"] == manifest["people"]
    assert totals["people_resolved"] == manifest["people_resolved"]
    assert totals["conversations"] == {
        "direct": manifest["direct_conversations"], "group": manifest["group_conversations"],
    }
    # Maya is reachable via SMS, iMessage-by-phone and iMessage-by-email: one conversation.
    maya_chats = conn.execute(
        "SELECT COUNT(*) FROM chat_map m JOIN conversations c USING (conv_id) WHERE c.title = 'Maya Patel'"
    ).fetchone()[0]
    assert maya_chats == 3
    assert totals["conversations_merged_from_multiple_chats"] == 2  # Maya + the duplicated group

    titles = {row[0] for row in conn.execute("SELECT title FROM conversations WHERE kind = 'group'")}
    assert {"Roommates", "Family", "Trip Crew"} <= titles
    assert "Group: Hannah Kim, Maya Patel, Priya Nair" in titles  # unnamed group gets member names

    # A contact stored as "(555) 010-0103" still matches the handle +15550100103.
    assert conn.execute("SELECT is_resolved FROM people WHERE display_name = 'Sam Rivera'").fetchone()[0] == 1
    # Numbers missing from Contacts stay as raw handles.
    unresolved = {row[0] for row in conn.execute("SELECT display_name FROM people WHERE is_resolved = 0")}
    assert unresolved == {"+15550100177", "night.owl@example.com", "262966"}
    conn.close()


def test_senders(cfg: Config) -> None:
    conn = open_app_db(cfg.paths.app_db)
    # Sent messages have no sender; every received non-system message has one.
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE is_from_me = 1 AND sender_id IS NOT NULL").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM messages WHERE is_from_me = 0 AND sender_id IS NULL AND kind != 'system'"
    ).fetchone()[0] == 0
    # A former group member who still has messages shows up as a participant.
    former = conn.execute(
        "SELECT COUNT(*) FROM conversation_members m JOIN conversations c USING (conv_id) "
        "JOIN people p USING (person_id) WHERE c.title = 'Roommates' AND p.display_name = 'Chris Novak'"
    ).fetchone()[0]
    assert former == 1
    conn.close()


def test_edited_messages_keep_latest_text_and_history(cfg: Config, fixture_small: FixtureResult) -> None:
    conn = open_app_db(cfg.paths.app_db)
    rows = conn.execute("SELECT text, edit_history FROM messages WHERE is_edited = 1").fetchall()
    assert rows
    for text, history in rows:
        versions = json.loads(history)
        assert len(versions) == 1
        assert versions[0]["text"].endswith(" *") and versions[0]["text"] != text
        assert not text.endswith(" *")
    # Evidence for eval questions is still present with its final wording.
    items = [json.loads(line) for line in fixture_small.eval_path.read_text().splitlines()]
    for item in items[:40]:
        for guid in item["evidence_guids"]:
            text = conn.execute("SELECT text FROM messages WHERE guid = ?", (guid,)).fetchone()[0]
            assert text
    conn.close()


def test_unsent_messages_have_no_text(cfg: Config) -> None:
    conn = open_app_db(cfg.paths.app_db)
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE kind = 'unsent' AND text IS NOT NULL").fetchone()[0] == 0
    conn.close()


# --- re-runnability -------------------------------------------------------------
def test_second_run_changes_nothing(cfg: Config) -> None:
    before = _content_fingerprint(cfg.paths.app_db)
    stats = run_ingest(cfg)
    assert stats["run"].get("messages_inserted", 0) == 0
    assert stats["run"].get("tapbacks_inserted", 0) == 0
    assert _content_fingerprint(cfg.paths.app_db) == before


def test_full_rerun_is_identical(cfg: Config) -> None:
    before = _content_fingerprint(cfg.paths.app_db)
    stats = run_ingest(cfg, full=True)
    assert stats["run"].get("messages_inserted", 0) == 0
    assert _content_fingerprint(cfg.paths.app_db) == before


def test_incremental_matches_fresh_ingest(tmp_path: Path) -> None:
    """Ingest an earlier state of the database, then the current one: the result must
    equal ingesting the current state from scratch — including edits, unsends and
    tapbacks that happened to old messages after the first run."""
    source = tmp_path / "source"
    midpoint = 1_720_000_000  # July 2024
    cfg = make_config(tmp_path / "incremental", source, {"ingest": {"lookback_rows": 50}})

    build_fixture(source, scale=0.3, until=midpoint)
    first = run_ingest(cfg)
    build_fixture(source, scale=0.3)  # same seed: same rows, plus everything after the midpoint
    second = run_ingest(cfg)

    assert first["run"]["messages_inserted"] > 0
    assert second["run"]["messages_inserted"] > 0
    assert second["run"]["rows_read"] < first["run"]["rows_read"] + second["run"]["messages_inserted"] + 500
    assert second["run"].get("edited_rows_reread", 0) > 0  # old rows edited/unsent after the midpoint

    fresh = make_config(tmp_path / "fresh", source)
    run_ingest(fresh)
    assert _content_fingerprint(cfg.paths.app_db) == _content_fingerprint(fresh.paths.app_db)


def test_contact_added_later_renames_person_and_conversation(tmp_path: Path, fixture_small: FixtureResult) -> None:
    source = tmp_path / "source"
    build_fixture(source, scale=0.3)
    cfg = make_config(tmp_path / "data", source)
    run_ingest(cfg)

    (source / "contacts.local.json").write_text(json.dumps({"+15550100177": "Riley Quinn"}))
    stats = run_ingest(cfg)
    assert stats["contacts"]["overrides"] == 1
    assert stats["totals"]["people_resolved"] == fixture_small.manifest["people_resolved"] + 1
    assert stats["totals"]["no_conversation"] == 0

    conn = open_app_db(cfg.paths.app_db)
    assert conn.execute("SELECT COUNT(*) FROM people WHERE display_name = '+15550100177'").fetchone()[0] == 0
    n_messages = conn.execute(
        "SELECT COUNT(*) FROM messages m JOIN conversations c USING (conv_id) "
        "WHERE c.title = 'Riley Quinn' AND c.kind = 'direct'"
    ).fetchone()[0]
    assert n_messages > 0
    # No conversation rows left behind from the old identity.
    assert conn.execute(
        "SELECT COUNT(*) FROM conversations WHERE conv_id NOT IN (SELECT conv_id FROM chat_map)"
    ).fetchone()[0] == 0
    conn.close()


def test_prune_removes_messages_deleted_from_chat_db(tmp_path: Path) -> None:
    source = tmp_path / "source"
    build_fixture(source, scale=0.3)
    cfg = make_config(tmp_path / "data", source)
    full = run_ingest(cfg)["totals"]["messages"]

    build_fixture(source, scale=0.3, until=1_720_000_000)  # the later messages "disappear"
    kept = run_ingest(cfg)
    assert kept["totals"]["messages"] == full  # default: history is retained
    pruned = run_ingest(cfg, prune_missing=True)
    assert pruned["run"]["pruned_missing"] > 0
    assert pruned["totals"]["messages"] < full


def test_legacy_schema_without_newer_columns(tmp_path: Path) -> None:
    source = tmp_path / "source"
    result = build_fixture(source, scale=0.3, legacy=True)
    stats = run_ingest(make_config(tmp_path / "data", source))
    expected = result.manifest["expected"]
    assert stats["totals"]["messages"] == expected["messages"]
    assert stats["totals"]["by_kind"] == _prefixed(expected, "kind:")
    assert stats["totals"]["edited"] == 0
    assert stats["totals"]["first_message_utc"].startswith("2023")  # second-resolution dates decoded


# --- safety ---------------------------------------------------------------------
def test_source_database_is_never_modified(tmp_path: Path) -> None:
    source = tmp_path / "source"
    result = build_fixture(source, scale=0.3)
    before = _file_hash(result.chat_db)
    files_before = sorted(p.name for p in source.iterdir())
    run_ingest(make_config(tmp_path / "data", source))
    assert _file_hash(result.chat_db) == before
    assert sorted(p.name for p in source.iterdir()) == files_before  # no -wal/-shm/-journal left behind


def test_readonly_connection_refuses_writes(fixture_small: FixtureResult) -> None:
    conn = connect_readonly(fixture_small.chat_db)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM message")
    conn.close()


def test_unreadable_chat_db_explains_full_disk_access(tmp_path: Path) -> None:
    blocked = tmp_path / "chat.db"
    blocked.mkdir()  # sqlite cannot open a directory: same failure mode as a TCC denial
    with pytest.raises(ChatDbAccessError, match="Full Disk Access"):
        snapshot_chat_db(blocked, tmp_path / "snapshot.db")
    with pytest.raises(FileNotFoundError):
        snapshot_chat_db(tmp_path / "missing.db", tmp_path / "snapshot.db")


def test_stats_contain_no_message_text(cfg: Config, ingested_template: tuple[Path, dict[str, Any]]) -> None:
    """The stats blob is what gets printed and logged: it must be aggregates only."""
    blob = json.dumps(ingested_template[1])
    conn = open_app_db(cfg.paths.app_db)
    texts = [row[0] for row in conn.execute("SELECT text FROM messages WHERE length(text) > 12 LIMIT 300")]
    names = [row[0] for row in conn.execute("SELECT display_name FROM people")]
    conn.close()
    assert not any(text in blob for text in texts)
    assert not any(name in blob for name in names)
