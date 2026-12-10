-- Explore: Style (dashboard/style.py). Derived and rebuilt by `imrag dashboard build`.
-- How people text: length, bursts, questions, links, photos, voice notes.
-- scope 'year': your messages ('me') and everyone's to you ('them') in every conversation, per year.
-- scope 'person': one-on-one conversations with at least 200 messages, you and them.

CREATE TABLE dash_style (
    scope      TEXT NOT NULL,            -- year | person
    key        TEXT NOT NULL,            -- 'YYYY' or the conv_id
    side       TEXT NOT NULL,            -- me | them
    messages   INTEGER NOT NULL,         -- text and attachment messages
    texts      INTEGER NOT NULL,         -- of which have text
    chars      INTEGER NOT NULL,         -- characters of text, all together
    turns      INTEGER NOT NULL,         -- runs of messages in a row from this side (a 6-hour silence also ends one)
    questions  INTEGER NOT NULL,         -- texts with a question mark
    links      INTEGER NOT NULL,         -- texts with a link
    long_texts INTEGER NOT NULL,         -- texts of 200+ characters
    photos     INTEGER NOT NULL,         -- image attachments
    videos     INTEGER NOT NULL,
    voice      INTEGER NOT NULL,         -- audio attachments (voice messages)
    PRIMARY KEY (scope, key, side)
) WITHOUT ROWID;
