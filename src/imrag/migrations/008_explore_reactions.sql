-- Explore: tapbacks on your messages. Derived and rebuilt by `imrag dashboard build`.
-- Only reactions still showing count (current_reactions): a removed tapback is gone.
-- A reaction's label is its kind (love, like, dislike, laugh, emphasize, question, sticker),
-- or the emoji itself for an emoji tapback.

-- Who reacts to your messages.
CREATE TABLE dash_reactors (
    person_id   INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    conv_id     INTEGER,                 -- their one-on-one conversation, if there is one
    reactions   INTEGER NOT NULL,        -- tapbacks they put on your messages
    my_messages INTEGER NOT NULL,        -- your messages in conversations they are in (what they could react to)
    labels      TEXT NOT NULL            -- JSON {label: count}
);

-- Your most-reacted messages: ids only. The API fetches the text when asked.
CREATE TABLE dash_top_reacted (
    msg_id    INTEGER PRIMARY KEY,
    conv_id   INTEGER NOT NULL,
    ts        INTEGER NOT NULL,
    reactions INTEGER NOT NULL,          -- tapbacks currently on it, from everyone else
    labels    TEXT NOT NULL              -- JSON {label: count}
);
CREATE INDEX dash_top_reacted_rank ON dash_top_reacted(reactions DESC, ts DESC);
