-- Where each attachment's file is, and whether it is on this Mac.
--
-- Additive only (new nullable columns), so a process that opened app.db
-- before this migration keeps working.
--
-- `filename` is the path exactly as chat.db stores it, usually starting with
-- "~/Library/Messages/Attachments/". About half the photos have a row but no
-- file: Messages in iCloud keeps them in the cloud until they are opened.
-- `on_disk` and `file_bytes` are refreshed on every ingest, because such a
-- file can appear later. `content_hash` is filled the first time the file is
-- read (by the caption queue) and cleared if the file's size changes.

ALTER TABLE attachments ADD COLUMN filename       TEXT;     -- as chat.db stores it ('~/Library/...')
ALTER TABLE attachments ADD COLUMN transfer_state INTEGER;  -- chat.db's raw value (5 = finished)
ALTER TABLE attachments ADD COLUMN on_disk        INTEGER;  -- 1 / 0 at the last ingest; NULL = never checked
ALTER TABLE attachments ADD COLUMN file_bytes     INTEGER;  -- size on disk at the last ingest
ALTER TABLE attachments ADD COLUMN content_hash   TEXT;     -- sha256 of the file, once read
ALTER TABLE attachments ADD COLUMN hashed_bytes   INTEGER;  -- file size when it was hashed
CREATE INDEX attachments_kind ON attachments(kind, on_disk);
