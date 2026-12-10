"""Precompute the tables only the Explore screens use (see explore.py for the API).

Called by build_dashboard() inside its transaction, after the main dash_* tables
exist. Each function fills one or two tables and returns a few aggregate counts.
None of them needs a model.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from imrag.config import Config
from imrag.dashboard.stats import percentile
from imrag.dashboard.words import distinctive, tokenize
from imrag.index import open_index
from imrag.index.store import IndexMismatch, IndexStore

NEW_CONVERSATION_GAP_S = 6 * 3600  # this much silence, and the next message starts a new conversation
DOUBLE_TEXT_GAP_S = 30 * 60  # a second message this long after your own, with no reply between
REPLY_WINDOW_S = 24 * 3600  # a later answer is a new conversation, not a reply (as in build.py)


MAP_LAYOUT = "tsne-2"  # part of the map's fingerprint: change it when the layout code changes, to rebuild the map
TSNE_MIN_WINDOWS = 50  # fewer windows than this and t-SNE has too little to work with: PCA instead
PERSON_MAP_MIN_WINDOWS = 40  # conversations with fewer windows get no map of their own
REGION_WORDS = 4  # words shown on each region's label
# A word in more than this share of a conversation's windows ("the", "lol", "yeah") is too
# common to name a region, even when one region happens to use it a bit more.
COMMON_WORD_SHARE = 0.2
# Words that never name a topic, however unevenly they are spread: English function words
# and texting filler. Only for region names; the Words tab ranks whole people and years,
# where these even out on their own.
_FILLER = """
a about after again all also am an and any are as at be because been before being but by can
could did do does doing don't dont down even for from get got had has have having he her here
hers him his how i i'd i'll i'm i've id ill im is isn't it it's its ive just like me more most my
no not now of off oh ok okay on one only or other our out over really she should so some still
such than that that's thats the their them then there they this those through to too u up us
very was wasn't we were what when where which while who why will with would yeah yes yet you
your you're youre lol haha hahaha omg
"""
FILLER_WORDS = frozenset(_FILLER.split())
SENDER = re.compile(r"^[^:\n]{1,60}: ")  # "Maya: " in front of a message line
BRACKETS = re.compile(r"\[[^\]]*\]")  # [photo], [2 links]: attachment placeholders
REACTIONS_NOTE = re.compile(r" \([^()]*\)$")  # " (❤️ Maya)" after a message: who reacted


Conversation = tuple[int, list[tuple[int, int]]]  # (conv_id, [(ts, is_from_me), ...] in time order)


class YearOf:
    """Find the local calendar year of a Unix timestamp quickly (a bisect, not a datetime per message)."""

    def __init__(self, tz: ZoneInfo, first_year: int = 2000, last_year: int = 2100) -> None:
        self.years = list(range(first_year, last_year + 1))
        self.starts = [int(datetime(year, 1, 1, tzinfo=tz).timestamp()) for year in self.years]

    def __call__(self, ts: int) -> str:
        return str(self.years[max(0, bisect_right(self.starts, ts) - 1)])


def direct_messages(conn: sqlite3.Connection) -> list[Conversation]:
    """Every one-on-one conversation's messages (text and attachments), loaded once for all builders."""
    conversations: list[Conversation] = []
    for conv_id, ts, is_from_me in conn.execute(
        "SELECT m.conv_id, m.ts, m.is_from_me FROM messages m JOIN conversations c USING (conv_id) "
        "WHERE c.kind = 'direct' AND m.kind IN ('text', 'attachment') ORDER BY m.conv_id, m.ts, m.msg_id"
    ):
        if not conversations or conversations[-1][0] != conv_id:
            conversations.append((conv_id, []))
        conversations[-1][1].append((ts, is_from_me))
    return conversations


def count_starts(rows: list[tuple[int, int]], year_of: YearOf) -> dict[str, list[int]]:
    """year -> [my_starts, their_starts, my_double_texts, their_double_texts] for one conversation.

    `rows` are (ts, is_from_me) in time order.
    """
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    previous: tuple[int, int] | None = None
    for ts, is_from_me in rows:
        year = year_of(ts)
        side = 0 if is_from_me else 1
        if previous is None or ts - previous[0] >= NEW_CONVERSATION_GAP_S:
            counts[year][side] += 1  # first message after a silence: a start
        elif previous[1] == is_from_me and ts - previous[0] >= DOUBLE_TEXT_GAP_S:
            counts[year][2 + side] += 1  # again, with no reply in between: a double text
        previous = (ts, is_from_me)
    return dict(counts)


def build_who_starts(conn: sqlite3.Connection, direct: list[Conversation], tz: ZoneInfo) -> dict[str, int]:
    """Fill dash_who_starts: per conversation and year, who started and who double-texted."""
    year_of = YearOf(tz)
    totals = [0, 0, 0, 0]
    for conv_id, rows in direct:
        counts = count_starts(rows, year_of)
        conn.executemany(
            "INSERT INTO dash_who_starts VALUES (?, ?, ?, ?, ?, ?)",
            [(conv_id, year, *values) for year, values in counts.items()],
        )
        for values in counts.values():
            totals = [a + b for a, b in zip(totals, values, strict=True)]
    return dict(zip(("my_starts", "their_starts", "my_double_texts", "their_double_texts"), totals, strict=True))


def reply_gaps(rows: list[tuple[int, int]], year_of: YearOf) -> dict[str, tuple[list[int], list[int]]]:
    """year -> (my reply times, their reply times) in seconds, for one conversation.

    A reply is the first message after the other person's message, sent within 24 hours.
    It counts in the year the reply was sent.
    """
    gaps: dict[str, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
    for (before, before_mine), (ts, is_from_me) in pairwise(rows):
        if before_mine != is_from_me and 0 <= ts - before <= REPLY_WINDOW_S:
            year = year_of(ts)
            gaps[year][0 if is_from_me else 1].append(ts - before)
    return dict(gaps)


def _median_p90(values: list[int]) -> tuple[int | None, int | None, int]:
    values = sorted(values)
    return percentile(values, 0.5), percentile(values, 0.9), len(values)


def build_reply_years(conn: sqlite3.Connection, direct: list[Conversation], tz: ZoneInfo) -> dict[str, int]:
    """Fill dash_reply_years: median and slow (90th percentile) reply times per conversation and year,
    plus every conversation pooled (conv_id 0)."""
    year_of = YearOf(tz)
    pooled: dict[str, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
    for conv_id, rows in direct:
        gaps = reply_gaps(rows, year_of)
        conn.executemany(
            "INSERT INTO dash_reply_years VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(conv_id, year, *_median_p90(mine), *_median_p90(theirs)) for year, (mine, theirs) in gaps.items()],
        )
        for year, (mine, theirs) in gaps.items():
            pooled[year][0].extend(mine)
            pooled[year][1].extend(theirs)
    conn.executemany(
        "INSERT INTO dash_reply_years VALUES (0, ?, ?, ?, ?, ?, ?, ?)",
        [(year, *_median_p90(mine), *_median_p90(theirs)) for year, (mine, theirs) in pooled.items()],
    )
    return {"years": len(pooled), "my_replies": sum(len(m) for m, _ in pooled.values()),
            "their_replies": sum(len(t) for _, t in pooled.values())}


TOP_REACTED = 200  # how many of your most-reacted messages to keep


def build_reactions(conn: sqlite3.Connection) -> dict[str, int]:
    """Fill dash_reactors and dash_top_reacted from the tapbacks others put on your messages."""
    # Every tapback still showing on one of your messages, with who left it. In a one-on-one
    # chat the reactor is the other person even if the handle is missing.
    rows = conn.execute(
        "SELECT m.msg_id, m.conv_id, m.ts, COALESCE(h.person_id, c.person_id) AS person_id, "
        "CASE WHEN r.kind = 'emoji' AND r.emoji IS NOT NULL THEN r.emoji ELSE r.kind END AS label "
        "FROM current_reactions r JOIN messages m ON m.guid = r.target_guid "
        "JOIN conversations c ON c.conv_id = m.conv_id LEFT JOIN handles h ON h.handle_rowid = r.handle_rowid "
        "WHERE r.is_from_me = 0 AND m.is_from_me = 1"
    ).fetchall()

    by_person: dict[int, Counter[str]] = defaultdict(Counter)
    by_message: dict[int, tuple[int, int, Counter[str]]] = {}
    for msg_id, conv_id, ts, person_id, label in rows:
        if person_id is not None:
            by_person[person_id][label] += 1
        by_message.setdefault(msg_id, (conv_id, ts, Counter()))[2][label] += 1

    # Your messages in each person's conversations: what they had the chance to react to.
    my_messages = dict(conn.execute(
        "SELECT cm.person_id, SUM(d.sent) FROM conversation_members cm JOIN dash_conversations d USING (conv_id) "
        "GROUP BY cm.person_id"
    ).fetchall())
    names = dict(conn.execute("SELECT person_id, display_name FROM people").fetchall())
    direct = dict(conn.execute("SELECT person_id, conv_id FROM conversations WHERE kind = 'direct'").fetchall())
    conn.executemany(
        "INSERT INTO dash_reactors VALUES (?, ?, ?, ?, ?, ?)",
        [(person_id, names.get(person_id, "?"), direct.get(person_id), sum(labels.values()),
          my_messages.get(person_id, 0), json.dumps(dict(labels.most_common()), ensure_ascii=False))
         for person_id, labels in by_person.items()],
    )
    top = sorted(by_message.items(), key=lambda item: (-sum(item[1][2].values()), -item[1][1]))[:TOP_REACTED]
    conn.executemany(
        "INSERT INTO dash_top_reacted VALUES (?, ?, ?, ?, ?)",
        [(msg_id, conv_id, ts, sum(labels.values()), json.dumps(dict(labels.most_common()), ensure_ascii=False))
         for msg_id, (conv_id, ts, labels) in top],
    )
    return {"reactions_received": len(rows), "messages_reacted": len(by_message), "reactors": len(by_person)}


WORDS_KEPT = 30  # distinctive words and emoji kept per scope
TOP_EMOJI_KEPT = 12  # most-used emoji kept per scope
SIGNIFICANT_Z = 1.96  # a z-score this high happens by chance about 1 time in 40
MIN_SCOPE_WORDS = 500  # a year or person with fewer words is left out: too little to compare


def _score_scope(conn: sqlite3.Connection, scope: str, key: str, messages: int,
                 words: Counter[str], emoji: Counter[str],
                 word_pool: Counter[str], emoji_pool: Counter[str]) -> None:
    """Store one scope's totals, its distinctive words and emoji, and its most-used emoji."""
    conn.execute("INSERT INTO dash_word_scopes VALUES (?, ?, ?, ?, ?)",
                 (scope, key, messages, sum(words.values()), sum(emoji.values())))
    rows: dict[tuple[str, str], tuple[int, float]] = {}
    for kind, target, pool in (("word", words, word_pool), ("emoji", emoji, emoji_pool)):
        scored = distinctive(target, pool)
        for item in scored[:WORDS_KEPT]:
            if item.z >= SIGNIFICANT_Z:
                rows[(kind, item.token)] = (item.n, item.z)
        if kind == "emoji":
            z_of = {item.token: item.z for item in scored}
            for token, n in target.most_common(TOP_EMOJI_KEPT):
                rows.setdefault((kind, token), (n, z_of.get(token, 0.0)))
    conn.executemany(
        "INSERT INTO dash_words VALUES (?, ?, ?, ?, ?, ?)",
        [(scope, key, kind, token, n, round(z, 2)) for (kind, token), (n, z) in rows.items()],
    )


def _pool(counts: dict[Any, Counter[str]]) -> Counter[str]:
    """Add up many Counters in place (sum() would copy the running total at every step)."""
    total: Counter[str] = Counter()
    for counter in counts.values():
        total.update(counter)
    return total


def build_words(conn: sqlite3.Connection, tz: ZoneInfo) -> dict[str, int]:
    """Fill dash_word_scopes and dash_words: your words by year, and each person's signature words."""
    year_of = YearOf(tz)
    # Tokens are collected in plain lists and counted once at the end: faster than a Counter per message.
    mine: dict[str, tuple[list[str], list[str]]] = defaultdict(lambda: ([], []))  # year -> (words, emoji)
    theirs: dict[int, tuple[list[str], list[str]]] = defaultdict(lambda: ([], []))  # one-on-one conv_id -> ...
    my_messages: Counter[str] = Counter()
    their_messages: Counter[int] = Counter()
    for conv_id, conv_kind, ts, is_from_me, text in conn.execute(
        "SELECT m.conv_id, c.kind, m.ts, m.is_from_me, m.text FROM messages m JOIN conversations c USING (conv_id) "
        "WHERE m.kind = 'text' AND m.text IS NOT NULL"
    ):
        if is_from_me:
            year = year_of(ts)
            lists = mine[year]
            my_messages[year] += 1
        elif conv_kind == "direct":
            lists = theirs[conv_id]
            their_messages[conv_id] += 1
        else:
            continue  # others' messages in group chats: not one person's voice to you
        words, emoji = tokenize(text)
        lists[0].extend(words)
        lists[1].extend(emoji)

    my_words = {year: Counter(w) for year, (w, _) in mine.items()}
    my_emoji = {year: Counter(e) for year, (_, e) in mine.items()}
    their_words = {conv_id: Counter(w) for conv_id, (w, _) in theirs.items()}
    their_emoji = {conv_id: Counter(e) for conv_id, (_, e) in theirs.items()}
    all_my_words, all_my_emoji = _pool(my_words), _pool(my_emoji)
    all_their_words, all_their_emoji = _pool(their_words), _pool(their_emoji)

    both_words, both_emoji = all_my_words.copy(), all_my_emoji.copy()
    both_words.update(all_their_words)
    both_emoji.update(all_their_emoji)
    _score_scope(conn, "me", "all", sum(my_messages.values()), all_my_words, all_my_emoji, both_words, both_emoji)
    years = [year for year in sorted(my_words) if sum(my_words[year].values()) >= MIN_SCOPE_WORDS]
    for year in years:
        _score_scope(conn, "year", year, my_messages[year], my_words[year], my_emoji[year], all_my_words, all_my_emoji)
    people = [c for c in sorted(their_words) if sum(their_words[c].values()) >= MIN_SCOPE_WORDS]
    for conv_id in people:
        _score_scope(conn, "person", str(conv_id), their_messages[conv_id], their_words[conv_id],
                     their_emoji[conv_id], all_their_words, all_their_emoji)
    return {"years": len(years), "people": len(people), "my_words": sum(all_my_words.values()),
            "their_words": sum(all_their_words.values())}


def pca_2d(matrix: np.ndarray[Any, Any]) -> tuple[np.ndarray[Any, Any], list[float]]:
    """Project rows onto their two main directions of variation (principal components).

    Returns (coords of shape (n, 2), [share of the total variance each axis explains]).
    The eigenvectors of the 1024x1024 covariance matrix are the directions; the two with
    the largest eigenvalues spread the windows out the most. An eigenvector's sign is
    arbitrary, so each is flipped to make its largest entry positive: the map then keeps
    its orientation from one build to the next.
    """
    centered = matrix - matrix.mean(axis=0)
    covariance = centered.T @ centered / max(1, len(matrix) - 1)
    eigenvalues, eigenvectors = np.linalg.eigh(covariance)  # ascending order
    top = eigenvectors[:, [-1, -2]]
    top *= np.sign(top[np.abs(top).argmax(axis=0), [0, 1]])
    total = float(eigenvalues.sum()) or 1.0
    return centered @ top, [float(eigenvalues[-1]) / total, float(eigenvalues[-2]) / total]


def to_unit_square(values: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Scale one axis to 0..1 using its 1st and 99th percentiles, so a few outliers don't squash the rest."""
    low, high = np.percentile(values, [1, 99])
    scaled: np.ndarray[Any, Any] = np.clip((values - low) / ((high - low) or 1.0), 0.0, 1.0)
    return scaled


def tsne_2d(matrix: np.ndarray[Any, Any], seed: int = 0) -> np.ndarray[Any, Any]:
    """Lay rows out in 2D so that each row's nearest neighbours (by cosine) stay near it.

    t-SNE, via openTSNE. On the real index it keeps far more true neighbours than PCA
    or UMAP (DECISIONS.md, "Explore map layout"). It starts from the PCA picture and
    is seeded, so the same vectors give the same map. Distances between far-apart
    groups mean little; only neighbourhoods do.
    """
    # Imported here, not at the top: only the map build needs it, and it loads scikit-learn.
    from openTSNE import TSNE

    perplexity = max(2.0, min(30.0, (len(matrix) - 1) / 3))  # t-SNE needs well over 3 * perplexity rows
    # neighbors="exact": scikit-learn's brute-force search. openTSNE's default here (Annoy)
    # took 494 s on the real 40k windows; exact took 52 s and kept slightly more neighbours.
    tsne = TSNE(perplexity=perplexity, metric="cosine", neighbors="exact", initialization="pca",
                random_state=seed, n_jobs=-1, verbose=False)
    coords: np.ndarray[Any, Any] = np.asarray(tsne.fit(np.asarray(matrix, dtype=np.float32)))
    return coords


def layout_2d(matrix: np.ndarray[Any, Any]) -> tuple[np.ndarray[Any, Any], str]:
    """(coords, method): t-SNE when there are enough rows, else PCA."""
    if len(matrix) >= TSNE_MIN_WINDOWS:
        return tsne_2d(matrix), "tsne"
    return pca_2d(matrix)[0], "pca"


def to_unit_box(coords: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Fit (n, 2) coords into 0..1 on both axes, with the SAME scale for x and y.

    A t-SNE distance means the same in every direction, so stretching one axis would
    distort the picture. The 0.5th to 99.5th percentiles set the scale, so a few strays
    don't shrink everything else; they are clipped to the edge.
    """
    low = np.percentile(coords, 0.5, axis=0)
    high = np.percentile(coords, 99.5, axis=0)
    span = float((high - low).max()) * 1.04 or 1.0
    boxed: np.ndarray[Any, Any] = np.clip((coords - (low + high) / 2) / span + 0.5, 0.0, 1.0)
    return boxed


def region_count(windows: int) -> int:
    """How many labelled regions a conversation's map gets: more for bigger maps, 3 to 12."""
    return int(np.clip(round(float(np.sqrt(windows / 10))), 3, 12))


def find_regions(coords: np.ndarray[Any, Any], k: int) -> np.ndarray[Any, Any]:
    """Split points on a map into k groups of nearby points (k-means), numbered biggest first."""
    from sklearn.cluster import KMeans  # comes with openTSNE

    k = max(1, min(k, len(coords)))
    labels = np.asarray(KMeans(n_clusters=k, n_init=4, random_state=0).fit_predict(coords))
    order = np.argsort(-np.bincount(labels, minlength=k), kind="stable")
    rank = np.empty(k, dtype=int)
    rank[order] = np.arange(k)
    renumbered: np.ndarray[Any, Any] = rank[labels]
    return renumbered


def window_words(text: str) -> list[str]:
    """The words people typed in a window's text (see chunking/render.py for its layout).

    Leaves out the header line ("Chat with ... — date"), the "Name: " in front of each
    message, attachment placeholders like [photo], and tapback notes like "(❤️ Maya)",
    so names and dates don't become a region's "distinctive words".
    """
    words: list[str] = []
    for line in text.split("\n")[1:]:
        line = REACTIONS_NOTE.sub("", SENDER.sub("", line, count=1))
        words += tokenize(BRACKETS.sub(" ", line))[0]
    return words


def open_index_if_built(cfg: Config) -> IndexStore | None:
    """The search index for `cfg`, or None if it has not been built (or was built differently).

    Call this before starting a write transaction on app.db: opening the index reads
    settings through a second app.db connection, which may need to write one.
    """
    try:
        return open_index(cfg)
    except (FileNotFoundError, IndexMismatch):
        return None


def build_map(conn: sqlite3.Connection, store: IndexStore | None) -> dict[str, Any]:
    """Fill the map tables from the search index's vectors, unless the index has not changed since last time.

    dash_map: every window on one map (t-SNE). dash_map_person and dash_map_regions: one
    map per conversation with at least PERSON_MAP_MIN_WINDOWS windows, laid out from its
    own windows only, split into regions named by their most distinctive words.
    """
    tables = ("dash_map", "dash_map_person", "dash_map_regions", "dash_map_source")
    if store is None:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")
        return {"points": 0, "person_maps": 0, "reused": False, "note": "no search index"}
    chunks, last_id = store.conn.execute("SELECT COUNT(*), COALESCE(MAX(chunk_id), 0) FROM chunks").fetchone()
    vectors = store.conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
    fingerprint = f"{MAP_LAYOUT}:{store.spec.index_id}:{chunks}:{last_id}:{vectors}"
    previous = conn.execute("SELECT fingerprint FROM dash_map_source WHERE id = 1").fetchone()
    if previous and previous[0] == fingerprint:
        return {"points": conn.execute("SELECT COUNT(*) FROM dash_map").fetchone()[0],
                "person_maps": conn.execute("SELECT COUNT(DISTINCT conv_id) FROM dash_map_person").fetchone()[0],
                "reused": True}

    chunk_ids, conv_ids, starts, _, matrix = store.embedded()
    sizes = dict(store.conn.execute("SELECT chunk_id, n_messages FROM chunks").fetchall())
    for table in tables[:-1]:
        conn.execute(f"DELETE FROM {table}")
    method = "pca"
    explained: list[float] = []  # PCA only: share of the variance on each axis
    person_maps = 0
    if len(chunk_ids) >= 3:
        if len(chunk_ids) >= TSNE_MIN_WINDOWS:
            coords, method = tsne_2d(matrix), "tsne"
        else:
            coords, explained = pca_2d(matrix)
        boxed = to_unit_box(coords)
        conn.executemany(
            "INSERT INTO dash_map VALUES (?, ?, ?, ?, ?, ?)",
            [(int(c), int(v), int(t), sizes.get(int(c), 0), round(float(x), 5), round(float(y), 5))
             for c, v, t, (x, y) in zip(chunk_ids, conv_ids, starts, boxed, strict=True)],
        )
        person_maps = build_person_maps(conn, store, chunk_ids, conv_ids, starts, matrix)
    conn.execute(
        "INSERT INTO dash_map_source (id, fingerprint, explained, built_at, method) VALUES (1, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET fingerprint = excluded.fingerprint, explained = excluded.explained, "
        "built_at = excluded.built_at, method = excluded.method",
        (fingerprint, json.dumps([round(e, 4) for e in explained]), int(time.time()), method),
    )
    return {"points": conn.execute("SELECT COUNT(*) FROM dash_map").fetchone()[0], "person_maps": person_maps,
            "method": method, "reused": False}


def build_person_maps(conn: sqlite3.Connection, store: IndexStore, chunk_ids: np.ndarray[Any, Any],
                      conv_ids: np.ndarray[Any, Any], starts: np.ndarray[Any, Any],
                      matrix: np.ndarray[Any, Any]) -> int:
    """One map per conversation with enough windows, with named regions. Returns how many were made."""
    values, counts = np.unique(conv_ids, return_counts=True)
    made = 0
    for conv_id in (int(v) for v in values[counts >= PERSON_MAP_MIN_WINDOWS]):
        rows = np.flatnonzero(conv_ids == conv_id)
        coords = to_unit_box(layout_2d(matrix[rows])[0])
        region = find_regions(coords, region_count(len(rows)))
        ids, ts = chunk_ids[rows], starts[rows]
        conn.executemany(
            "INSERT INTO dash_map_person VALUES (?, ?, ?, ?, ?)",
            [(conv_id, int(c), round(float(x), 5), round(float(y), 5), int(r))
             for c, (x, y), r in zip(ids, coords, region, strict=True)],
        )
        texts = dict(store.conn.execute("SELECT chunk_id, text FROM chunks WHERE conv_id = ?", (conv_id,)).fetchall())
        words_by_region: list[Counter[str]] = [Counter() for _ in range(int(region.max()) + 1)]
        windows_with: Counter[str] = Counter()  # in how many of this conversation's windows each word appears
        for c, r in zip(ids, region, strict=True):
            words = window_words(texts.get(int(c), ""))
            words_by_region[int(r)].update(words)
            windows_with.update(set(words))
        everything: Counter[str] = Counter()
        for counter in words_by_region:
            everything.update(counter)
        too_common = {w for w, k in windows_with.items() if k > COMMON_WORD_SHARE * len(rows)}
        for r, counter in enumerate(words_by_region):
            members = np.flatnonzero(region == r)
            middle = coords[members].mean(axis=0)
            label_at = members[int(np.argmin(((coords[members] - middle) ** 2).sum(axis=1)))]
            words = [s.token for s in distinctive(counter, everything)
                     if s.z >= 1.96 and s.token not in too_common and s.token not in FILLER_WORDS][:REGION_WORDS]
            from_ts, to_ts = np.percentile(ts[members], [10, 90])
            conn.execute(
                "INSERT INTO dash_map_regions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (conv_id, r, round(float(coords[label_at, 0]), 5), round(float(coords[label_at, 1]), 5),
                 len(members), int(from_ts), int(to_ts), json.dumps(words, ensure_ascii=False)),
            )
        made += 1
    return made
