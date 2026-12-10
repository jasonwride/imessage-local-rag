-- Explore map, version 2: t-SNE instead of PCA, plus one map per conversation with
-- labelled regions. See DECISIONS.md, "Explore map layout". Derived by
-- `imrag dashboard build` (explore_build.build_map) and, like dash_map, recomputed only
-- when the search index changes.

-- 'pca' or 'tsne': how dash_map was laid out. `explained` only means something for PCA.
ALTER TABLE dash_map_source ADD COLUMN method TEXT NOT NULL DEFAULT 'pca';

-- Each conversation with enough windows gets its own map, laid out from its windows alone.
CREATE TABLE dash_map_person (
    conv_id  INTEGER NOT NULL,
    chunk_id INTEGER NOT NULL,           -- the window's id in the search index (also in dash_map)
    x        REAL NOT NULL,              -- 0..1, same scale on both axes
    y        REAL NOT NULL,
    region   INTEGER NOT NULL,           -- dash_map_regions.region within this conversation
    PRIMARY KEY (conv_id, chunk_id)
);

-- Groups of nearby windows on a conversation's map, named by their most distinctive words.
CREATE TABLE dash_map_regions (
    conv_id INTEGER NOT NULL,
    region  INTEGER NOT NULL,            -- 0, 1, ... biggest region first
    x       REAL NOT NULL,               -- where the label goes: the window nearest the region's middle
    y       REAL NOT NULL,
    windows INTEGER NOT NULL,
    from_ts INTEGER NOT NULL,            -- the middle 80% of the region's windows start
    to_ts   INTEGER NOT NULL,            -- between from_ts and to_ts
    words   TEXT NOT NULL,               -- JSON list: up to 4 words, most distinctive first
    PRIMARY KEY (conv_id, region)
);
