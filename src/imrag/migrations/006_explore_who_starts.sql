-- Explore: who starts conversations, and double-texting (one-on-one conversations only).
-- Derived and rebuilt by `imrag dashboard build`, like the other dash_* tables.
--
-- A "start" is the first message after at least 6 hours of silence in the conversation.
-- A "double text" is a message sent at least 30 minutes after your own previous message,
-- with no reply in between (and less than 6 hours later; after that it counts as a start).
-- year is 'YYYY' in the display timezone.

CREATE TABLE dash_who_starts (
    conv_id            INTEGER NOT NULL,
    year               TEXT NOT NULL,
    my_starts          INTEGER NOT NULL,
    their_starts       INTEGER NOT NULL,
    my_double_texts    INTEGER NOT NULL,
    their_double_texts INTEGER NOT NULL,
    PRIMARY KEY (conv_id, year)
) WITHOUT ROWID;
