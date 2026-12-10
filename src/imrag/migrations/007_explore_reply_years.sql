-- Explore: reply speed by year, both directions (one-on-one conversations only).
-- Derived and rebuilt by `imrag dashboard build`. Same definition as dash_response_times:
-- a reply is the first message after the other person's message, within 24 hours.
-- conv_id 0 holds every one-on-one conversation pooled together.

CREATE TABLE dash_reply_years (
    conv_id        INTEGER NOT NULL,
    year           TEXT NOT NULL,        -- 'YYYY' in the display timezone
    my_median_s    INTEGER,
    my_p90_s       INTEGER,
    my_replies     INTEGER NOT NULL,
    their_median_s INTEGER,
    their_p90_s    INTEGER,
    their_replies  INTEGER NOT NULL,
    PRIMARY KEY (conv_id, year)
) WITHOUT ROWID;
