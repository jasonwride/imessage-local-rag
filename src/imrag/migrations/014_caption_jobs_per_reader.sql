-- One caption job per (attachment, reader, prompt version) instead of one per attachment.
--
-- With one row per attachment, running another reader (Apple Vision, the videos'
-- sound pass) overwrote the row, so the next run of the first reader saw every
-- photo as new: cached readings came back quickly, but every earlier failure was
-- retried at full cost. Now each reader keeps its own progress and failures.

CREATE TABLE caption_jobs_new (
    att_id         INTEGER NOT NULL,     -- attachments.att_id
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending | done | failed | skipped
    reason         TEXT,                 -- skipped: not_on_disk | no_path; failed: error class only
    attempts       INTEGER NOT NULL DEFAULT 0,
    result_key     TEXT,                 -- captions.cache_key once done
    updated_at     INTEGER NOT NULL,
    PRIMARY KEY (att_id, model, prompt_version)
);

-- Every reading already in the cache is a finished job for its reader...
INSERT OR IGNORE INTO caption_jobs_new (att_id, model, prompt_version, status, result_key, updated_at)
SELECT a.att_id, c.model, c.prompt_version, 'done', c.cache_key, c.created_at
FROM attachments a JOIN captions c ON c.content_hash = a.content_hash
WHERE a.kind IN ('image', 'video', 'audio') AND a.is_sticker = 0;

-- ...and the old rows keep what else they knew (pending, failed, skipped).
INSERT OR IGNORE INTO caption_jobs_new
SELECT att_id, model, prompt_version, status, reason, attempts, result_key, updated_at FROM caption_jobs;

DROP TABLE caption_jobs;
ALTER TABLE caption_jobs_new RENAME TO caption_jobs;
CREATE INDEX caption_jobs_reader ON caption_jobs(model, prompt_version, status);
