-- Explore: Rhythms (dashboard/rhythms.py). Derived and rebuilt by `imrag dashboard build`.
-- Times are in the display timezone. A "night" runs until 5 am: a text at 1 am belongs
-- to the evening before, so "your last text of the day" can be after midnight.

-- Messages per year and hour of the day, all conversations (text and attachments).
CREATE TABLE dash_rhythm_hours (
    year     TEXT NOT NULL,              -- 'YYYY'
    hour     INTEGER NOT NULL,           -- 0..23
    sent     INTEGER NOT NULL,
    received INTEGER NOT NULL,
    PRIMARY KEY (year, hour)
) WITHOUT ROWID;

-- Your day, per year: when your first and last texts of the day usually are.
CREATE TABLE dash_rhythm_years (
    year        TEXT PRIMARY KEY,
    days        INTEGER NOT NULL,        -- days on which you sent at least 3 messages (only these count below)
    first_min   INTEGER NOT NULL,        -- median minute of your first text, counted from 5 am
    last_min    INTEGER NOT NULL,        -- median minute of your last text, counted from 5 am (> 1140 = after midnight)
    late_sent   INTEGER NOT NULL,        -- your messages sent from midnight to 4:59 am
    early_sent  INTEGER NOT NULL,        -- your messages sent from 5 am to 7:59 am
    sent        INTEGER NOT NULL         -- all your messages that year
) WITHOUT ROWID;

-- Long silences in one-on-one conversations with at least 100 messages, and how they ended.
CREATE TABLE dash_silences (
    conv_id      INTEGER NOT NULL,
    start_ts     INTEGER NOT NULL,       -- the last message before the silence
    end_ts       INTEGER NOT NULL,       -- the message that broke it
    broken_by_me INTEGER NOT NULL,       -- 1 if you sent that message
    week_after   INTEGER NOT NULL,       -- messages in the 7 days from end_ts (did it pick back up?)
    PRIMARY KEY (conv_id, start_ts)
) WITHOUT ROWID;

-- Marathons: the longest stretches of back-and-forth with no 20-minute pause (each conversation's top 20 by messages).
CREATE TABLE dash_marathons (
    conv_id  INTEGER NOT NULL,
    start_ts INTEGER NOT NULL,
    end_ts   INTEGER NOT NULL,
    messages INTEGER NOT NULL,
    mine     INTEGER NOT NULL,           -- of which you sent
    PRIMARY KEY (conv_id, start_ts)
) WITHOUT ROWID;
