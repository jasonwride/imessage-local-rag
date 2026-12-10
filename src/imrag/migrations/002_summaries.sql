-- Summarization queue and cache.
--
-- `summary_jobs` is the queue: one row per unit of work (a conversation-month,
-- one part of a long month, a conversation profile, a recent thread). Its
-- status is what makes the job resumable.
--
-- `summaries` is the cache: results keyed by exactly what produced them
-- (kind + model + prompt version + hash of the input text). Re-running with
-- the same inputs costs nothing; changing the model or the prompt version
-- never overwrites older results, so switching back is free too.

CREATE TABLE summaries (
    cache_key      TEXT PRIMARY KEY,     -- sha1(kind | model | prompt_version | input_hash)
    kind           TEXT NOT NULL,
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    input_hash     TEXT NOT NULL,
    output         TEXT NOT NULL,        -- JSON produced by the model
    input_chars    INTEGER NOT NULL,
    seconds        REAL NOT NULL,
    created_at     INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE summary_jobs (
    job_id         INTEGER PRIMARY KEY,
    kind           TEXT NOT NULL,        -- month_part | month | contact | thread
    unit_key       TEXT NOT NULL,        -- e.g. 'conv:12:2024-03', 'conv:12:2024-03:part:1', 'conv:12'
    conv_id        INTEGER NOT NULL,
    period         TEXT,                 -- 'YYYY-MM' for month units; NULL for a conversation profile
    start_ts       INTEGER,              -- first and last message covered
    end_ts         INTEGER,
    n_messages     INTEGER NOT NULL DEFAULT 0,
    input_hash     TEXT NOT NULL,
    input_chars    INTEGER NOT NULL,
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending | done | failed
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT,                 -- error class only, never content
    result_key     TEXT,                 -- summaries.cache_key once done
    updated_at     INTEGER NOT NULL,
    UNIQUE (kind, unit_key)
);
CREATE INDEX summary_jobs_status ON summary_jobs(status, kind);
CREATE INDEX summary_jobs_conv ON summary_jobs(conv_id, period);
