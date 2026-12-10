-- Dashboard data layer: everything a UI needs, precomputed by `imrag dashboard build`.
-- These tables are derived and fully rebuilt on each build; never edit them by hand.
-- All days, hours and months are in the display timezone (see dash_meta 'timezone').
-- "Messages" here means text and attachment messages (not tapbacks, app bubbles or system rows).

CREATE TABLE dash_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                  -- JSON
) WITHOUT ROWID;

-- Activity over time. Roll up to weeks or months with GROUP BY.
CREATE TABLE dash_daily (
    day      TEXT NOT NULL,              -- 'YYYY-MM-DD'
    conv_id  INTEGER NOT NULL,
    sent     INTEGER NOT NULL,
    received INTEGER NOT NULL,
    PRIMARY KEY (day, conv_id)
) WITHOUT ROWID;
CREATE INDEX dash_daily_conv ON dash_daily(conv_id, day);

-- Busiest hours: a weekday x hour grid per conversation.
CREATE TABLE dash_hourly (
    dow      INTEGER NOT NULL,           -- 0 = Monday ... 6 = Sunday
    hour     INTEGER NOT NULL,           -- 0..23
    conv_id  INTEGER NOT NULL,
    sent     INTEGER NOT NULL,
    received INTEGER NOT NULL,
    PRIMARY KEY (conv_id, dow, hour)
) WITHOUT ROWID;

-- Reply times in direct conversations. A reply is the first message after the
-- other person's message, sent within 24 hours of it. period is 'YYYY-MM' or 'all'.
CREATE TABLE dash_response_times (
    conv_id        INTEGER NOT NULL,
    period         TEXT NOT NULL,
    my_median_s    INTEGER,
    my_p90_s       INTEGER,
    my_replies     INTEGER NOT NULL,
    their_median_s INTEGER,
    their_p90_s    INTEGER,
    their_replies  INTEGER NOT NULL,
    PRIMARY KEY (conv_id, period)
) WITHOUT ROWID;

-- One card per conversation.
CREATE TABLE dash_conversations (
    conv_id            INTEGER PRIMARY KEY,
    title              TEXT NOT NULL,
    kind               TEXT NOT NULL,    -- direct | group
    members            TEXT NOT NULL,    -- JSON array of display names (without you)
    messages           INTEGER NOT NULL,
    sent               INTEGER NOT NULL,
    received           INTEGER NOT NULL,
    attachments        INTEGER NOT NULL,
    reactions_given    INTEGER NOT NULL,
    reactions_received INTEGER NOT NULL,
    first_ts           INTEGER NOT NULL,
    last_ts            INTEGER NOT NULL,
    active_days        INTEGER NOT NULL,
    longest_streak     INTEGER NOT NULL, -- consecutive days with at least one message
    profile            TEXT,             -- JSON {summary, recent, topics} from the summarizer, or NULL
    top_topics         TEXT NOT NULL     -- JSON [{topic, messages}], from monthly summaries
);

-- Monthly summaries per conversation (the timeline view).
CREATE TABLE dash_month_summaries (
    conv_id    INTEGER NOT NULL,
    period     TEXT NOT NULL,            -- 'YYYY-MM'
    messages   INTEGER NOT NULL,
    summary    TEXT NOT NULL,
    highlights TEXT NOT NULL,            -- JSON array of strings
    topics     TEXT NOT NULL,            -- JSON array of topic labels
    tone       TEXT NOT NULL,
    PRIMARY KEY (conv_id, period)
) WITHOUT ROWID;

-- Topics over time. A month's messages are split evenly across its topics,
-- so summing `messages` over topics gives the summarized message count.
CREATE TABLE dash_topics (
    period   TEXT NOT NULL,              -- 'YYYY-MM'
    topic    TEXT NOT NULL,
    conv_id  INTEGER NOT NULL,
    messages REAL NOT NULL,
    PRIMARY KEY (period, topic, conv_id)
) WITHOUT ROWID;

-- Recent threads: exchanges in the last weeks, each with a short title.
CREATE TABLE dash_threads (
    thread_id INTEGER PRIMARY KEY,
    conv_id   INTEGER NOT NULL,
    start_ts  INTEGER NOT NULL,
    end_ts    INTEGER NOT NULL,
    messages  INTEGER NOT NULL,
    title     TEXT NOT NULL,
    summary   TEXT NOT NULL
);
CREATE INDEX dash_threads_recent ON dash_threads(end_ts DESC);
