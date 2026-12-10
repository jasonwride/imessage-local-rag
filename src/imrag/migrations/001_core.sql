-- Core tables: the normalized mirror of chat.db.
-- Identity notes (see DECISIONS.md):
--   * a "person" is a Contacts entry, or a bare handle when no contact matches
--   * a "conversation" merges every chat.db chat row that is the same thread
--     (e.g. the SMS and iMessage chats with one person)
--   * messages are keyed by Apple's guid, which survives a database rebuild

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE people (
    person_id    INTEGER PRIMARY KEY,
    person_key   TEXT NOT NULL UNIQUE,   -- 'name:<casefolded name>' or 'handle:<normalized id>'
    display_name TEXT NOT NULL,
    is_resolved  INTEGER NOT NULL        -- 1 = name came from Contacts or the override file
);

CREATE TABLE handles (
    handle_rowid INTEGER PRIMARY KEY,    -- chat.db handle.ROWID
    identifier   TEXT NOT NULL,          -- phone/email exactly as Messages stores it
    normalized   TEXT NOT NULL,          -- see ingest/contacts.py:normalize_handle
    service      TEXT,
    person_id    INTEGER NOT NULL REFERENCES people(person_id)
);
CREATE INDEX handles_person ON handles(person_id);

CREATE TABLE conversations (
    conv_id   INTEGER PRIMARY KEY,
    conv_key  TEXT NOT NULL UNIQUE,      -- 'direct:<person_key>' or 'group:<chat_identifier>'
    kind      TEXT NOT NULL CHECK (kind IN ('direct', 'group')),
    title     TEXT NOT NULL,
    person_id INTEGER REFERENCES people(person_id)   -- direct conversations only
);

CREATE TABLE chat_map (                  -- chat.db chat row -> merged conversation
    chat_rowid INTEGER PRIMARY KEY,
    conv_id    INTEGER NOT NULL REFERENCES conversations(conv_id),
    chat_guid  TEXT,
    service    TEXT
);

CREATE TABLE conversation_members (
    conv_id   INTEGER NOT NULL REFERENCES conversations(conv_id),
    person_id INTEGER NOT NULL REFERENCES people(person_id),
    PRIMARY KEY (conv_id, person_id)
) WITHOUT ROWID;

CREATE TABLE messages (
    msg_id           INTEGER PRIMARY KEY,
    guid             TEXT NOT NULL UNIQUE,
    source_rowid     INTEGER NOT NULL,   -- chat.db message.ROWID (ingest watermark)
    chat_rowid       INTEGER,
    conv_id          INTEGER REFERENCES conversations(conv_id),
    handle_rowid     INTEGER,
    sender_id        INTEGER REFERENCES people(person_id),  -- NULL when is_from_me = 1
    is_from_me       INTEGER NOT NULL,
    ts               INTEGER NOT NULL,   -- Unix seconds, UTC
    kind             TEXT NOT NULL,      -- text | attachment | system | app | sticker | unsent | empty
    text             TEXT,
    text_source      TEXT NOT NULL,      -- text | attributed_body | decode_failed | none
    service          TEXT,
    reply_to_guid    TEXT,               -- inline-reply parent
    is_edited        INTEGER NOT NULL DEFAULT 0,
    edit_history     TEXT,               -- JSON [{"ts": .., "text": ..}] of earlier versions
    n_attachments    INTEGER NOT NULL DEFAULT 0,
    attachment_kinds TEXT,               -- 'image,image,video' (denormalized for rendering)
    system_event     TEXT,               -- group_rename | member_added | member_removed | other
    app_bundle       TEXT
);
CREATE INDEX messages_conv_ts ON messages(conv_id, ts, msg_id);
CREATE INDEX messages_ts ON messages(ts);
CREATE INDEX messages_source_rowid ON messages(source_rowid);

CREATE TABLE attachments (
    att_id        INTEGER PRIMARY KEY,   -- chat.db attachment.ROWID
    msg_guid      TEXT NOT NULL,
    kind          TEXT NOT NULL,         -- image | video | audio | pdf | contact | location | file
    mime_type     TEXT,
    uti           TEXT,
    transfer_name TEXT,
    total_bytes   INTEGER,
    is_sticker    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX attachments_msg ON attachments(msg_guid);

-- Tapbacks are stored as events (add / remove), exactly as chat.db records them.
CREATE TABLE reactions (
    guid         TEXT PRIMARY KEY,       -- the tapback row's own guid
    source_rowid INTEGER NOT NULL,
    target_guid  TEXT NOT NULL,          -- message being reacted to
    target_part  INTEGER NOT NULL DEFAULT 0,
    is_from_me   INTEGER NOT NULL,
    handle_rowid INTEGER,
    kind         TEXT NOT NULL,          -- love | like | dislike | laugh | emphasize | question | emoji | sticker
    emoji        TEXT,
    is_removal   INTEGER NOT NULL,
    ts           INTEGER NOT NULL
);
CREATE INDEX reactions_target ON reactions(target_guid);

-- The reactions currently showing on each message: each actor's latest event,
-- unless that event was a removal.
CREATE VIEW current_reactions AS
SELECT r.*
FROM reactions r
WHERE r.is_removal = 0
  AND NOT EXISTS (
      SELECT 1 FROM reactions later
      WHERE later.target_guid = r.target_guid
        AND later.target_part = r.target_part
        AND later.is_from_me = r.is_from_me
        AND COALESCE(later.handle_rowid, 0) = COALESCE(r.handle_rowid, 0)
        AND (later.ts > r.ts OR (later.ts = r.ts AND later.source_rowid > r.source_rowid))
  );

CREATE TABLE ingest_runs (
    run_id      INTEGER PRIMARY KEY,
    started_at  INTEGER NOT NULL,
    finished_at INTEGER,
    mode        TEXT NOT NULL,           -- incremental | full
    stats       TEXT                     -- JSON aggregates only; never message content
);
