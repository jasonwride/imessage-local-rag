-- Photo captions: a cache and a queue, modeled on the summary tables (002).
--
-- `captions` is the cache, keyed by exactly what produced a caption: the
-- file's content hash, the model and the prompt version. The same picture
-- sent to three chats is captioned once, and switching model or prompt never
-- overwrites older captions, so switching back is free.
--
-- `caption_jobs` is the queue: one row per image attachment (stickers left
-- out). Its status is what makes a run resumable.
--
-- Additive only: new tables, nothing existing is changed.

CREATE TABLE captions (
    cache_key      TEXT PRIMARY KEY,     -- sha1(content_hash | model | prompt_version)
    content_hash   TEXT NOT NULL,        -- attachments.content_hash
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    caption        TEXT NOT NULL,        -- what goes into the window text: description, then visible text
    has_text       INTEGER NOT NULL,     -- 1 if the model read any text in the picture
    sent_bytes     INTEGER NOT NULL,     -- size of the image as sent (after any conversion)
    converted      INTEGER NOT NULL,     -- 1 if it went through sips (HEIC, GIF, TIFF, large photos)
    seconds        REAL NOT NULL,
    created_at     INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX captions_hash ON captions(content_hash, model, prompt_version);

CREATE TABLE caption_jobs (
    att_id         INTEGER PRIMARY KEY,  -- attachments.att_id
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending | done | failed | skipped
    reason         TEXT,                 -- skipped: not_on_disk | no_path; failed: error class only
    attempts       INTEGER NOT NULL DEFAULT 0,
    result_key     TEXT,                 -- captions.cache_key once done
    updated_at     INTEGER NOT NULL
);
CREATE INDEX caption_jobs_status ON caption_jobs(status);
