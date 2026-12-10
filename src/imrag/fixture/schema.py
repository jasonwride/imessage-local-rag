"""DDL for the synthetic databases, using Apple's real table and column names.

Only the columns the pipeline reads (plus a few neighbours) are created.
`LEGACY_MISSING` lists columns that older macOS versions do not have, so a
"legacy" fixture can prove the reader copes without them.
"""

from __future__ import annotations

LEGACY_MISSING = (
    "date_edited", "date_retracted", "message_summary_info", "thread_originator_guid",
    "associated_message_emoji",
)

_MESSAGE_COLUMNS = """
    ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT UNIQUE NOT NULL,
    text TEXT,
    handle_id INTEGER DEFAULT 0,
    attributedBody BLOB,
    service TEXT,
    date INTEGER,
    date_read INTEGER,
    date_delivered INTEGER,
    is_from_me INTEGER DEFAULT 0,
    is_system_message INTEGER DEFAULT 0,
    cache_has_attachments INTEGER DEFAULT 0,
    cache_roomnames TEXT,
    is_audio_message INTEGER DEFAULT 0,
    item_type INTEGER DEFAULT 0,
    group_title TEXT,
    group_action_type INTEGER DEFAULT 0,
    associated_message_guid TEXT,
    associated_message_type INTEGER DEFAULT 0,
    balloon_bundle_id TEXT,
    payload_data BLOB,
    expressive_send_style_id TEXT,
    message_summary_info BLOB,
    thread_originator_guid TEXT,
    date_retracted INTEGER DEFAULT 0,
    date_edited INTEGER DEFAULT 0,
    associated_message_emoji TEXT
"""


def chat_db_ddl(*, legacy: bool = False) -> str:
    columns = [line.strip().rstrip(",") for line in _MESSAGE_COLUMNS.strip().splitlines()]
    if legacy:
        columns = [col for col in columns if col.split()[0] not in LEGACY_MISSING]
    message = "CREATE TABLE message (\n    " + ",\n    ".join(columns) + "\n);"
    recoverable = "" if legacy else (
        "CREATE TABLE chat_recoverable_message_join ("
        "chat_id INTEGER, message_id INTEGER, delete_date INTEGER, PRIMARY KEY (chat_id, message_id));"
    )
    return f"""
{message}
CREATE TABLE handle (
    ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL,
    country TEXT,
    service TEXT NOT NULL,
    uncanonicalized_id TEXT,
    person_centric_id TEXT,
    UNIQUE (id, service)
);
CREATE TABLE chat (
    ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT UNIQUE NOT NULL,
    style INTEGER,
    chat_identifier TEXT,
    service_name TEXT,
    display_name TEXT,
    group_id TEXT
);
CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER, UNIQUE (chat_id, handle_id));
CREATE TABLE chat_message_join (
    chat_id INTEGER, message_id INTEGER, message_date INTEGER DEFAULT 0,
    PRIMARY KEY (chat_id, message_id)
);
CREATE INDEX chat_message_join_idx_message_id_only ON chat_message_join(message_id);
CREATE TABLE attachment (
    ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT UNIQUE NOT NULL,
    filename TEXT,
    uti TEXT,
    mime_type TEXT,
    transfer_name TEXT,
    total_bytes INTEGER DEFAULT 0,
    transfer_state INTEGER DEFAULT 0,
    is_sticker INTEGER DEFAULT 0,
    hide_attachment INTEGER DEFAULT 0
);
CREATE TABLE message_attachment_join (
    message_id INTEGER, attachment_id INTEGER, UNIQUE (message_id, attachment_id)
);
{recoverable}
"""


ADDRESSBOOK_DDL = """
CREATE TABLE ZABCDRECORD (
    Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME TEXT, ZLASTNAME TEXT, ZNICKNAME TEXT, ZORGANIZATION TEXT
);
CREATE TABLE ZABCDPHONENUMBER (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZFULLNUMBER TEXT);
CREATE TABLE ZABCDEMAILADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZADDRESS TEXT);
"""
