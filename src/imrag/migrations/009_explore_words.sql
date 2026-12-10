-- Explore: words and emoji. Derived and rebuilt by `imrag dashboard build`.
-- Only text messages count (no app bubbles, no attachments; tapbacks are not messages).
-- Words and emoji are message-derived content, like message text.
--
-- A scope is one body of text compared with a pool (see dashboard/words.py):
--   scope 'me',     key 'all':     everything you wrote, against everything you wrote and received one-on-one
--   scope 'year',   key '2023':    what you wrote that year, against what you wrote in every year
--   scope 'person', key conv_id:   what they wrote to you one-on-one, against what everyone wrote to you one-on-one

CREATE TABLE dash_word_scopes (
    scope    TEXT NOT NULL,
    key      TEXT NOT NULL,
    messages INTEGER NOT NULL,           -- text messages in the scope
    words    INTEGER NOT NULL,           -- word tokens
    emoji    INTEGER NOT NULL,           -- emoji tokens
    PRIMARY KEY (scope, key)
) WITHOUT ROWID;

-- Only a short list per scope: the most distinctive words and emoji (z >= 1.96), and
-- the most-used emoji. `z` is the log-odds z-score; `n` the count in the scope.
CREATE TABLE dash_words (
    scope TEXT NOT NULL,
    key   TEXT NOT NULL,
    kind  TEXT NOT NULL,                 -- word | emoji
    token TEXT NOT NULL,
    n     INTEGER NOT NULL,
    z     REAL NOT NULL,
    PRIMARY KEY (scope, key, kind, token)
) WITHOUT ROWID;
