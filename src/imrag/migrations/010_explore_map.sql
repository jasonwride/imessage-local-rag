-- Explore: a 2D map of every window by meaning. Derived by `imrag dashboard build`
-- from the search index's vectors (PCA to two dimensions; see explore_build.build_map).
--
-- Unlike the other dash_* tables, this one is NOT wiped on every build: it is
-- recomputed only when the index changes, because loading every vector takes a while.
-- dash_map_source records which index state the map was made from.

CREATE TABLE dash_map (
    chunk_id   INTEGER PRIMARY KEY,      -- the window's id in the search index
    conv_id    INTEGER NOT NULL,
    start_ts   INTEGER NOT NULL,
    n_messages INTEGER NOT NULL,
    x          REAL NOT NULL,            -- 0..1 (the middle 98% of windows; outliers clipped to the edge)
    y          REAL NOT NULL
);

CREATE TABLE dash_map_source (
    id          INTEGER PRIMARY KEY CHECK (id = 1),  -- one row
    fingerprint TEXT NOT NULL,           -- index id, window count, last window id, vector count
    explained   TEXT NOT NULL,           -- JSON [share of variance on x, on y]
    built_at    INTEGER NOT NULL
);
