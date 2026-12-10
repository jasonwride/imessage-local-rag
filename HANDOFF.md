# HANDOFF: building the dashboard UI

This file is for whoever builds the dashboard UI on top of the data layer. You should not need to read the pipeline code. Everything the UI needs comes from a small local HTTP API; the same data is also in SQLite tables if you prefer to read them directly.

Some tables are empty until a model host has done its part (summaries, captions); every view needs an empty state. To build the UI without any models, use the demo (`bash scripts/demo.sh`).

## Ground rules (these do not change)

- **Local only.** The UI must not load anything from the internet at runtime: no CDN scripts, web fonts, analytics, error reporting or map tiles. Bundle every asset. These are other people's messages too.
- **The UI talks only to the local API** at `http://127.0.0.1:8765`. It never opens SQLite files that contain message text for writing, and never touches `~/Library/Messages`.
- **No message data in git.** Fixtures and screenshots for the UI must come from the synthetic dataset (below), never from real data.
- The API allows browser requests from `http://localhost:*` and `http://127.0.0.1:*` only, so a dev server on this machine works and nothing else does.

## Run it

Setup is in [README.md](README.md). With the environment installed:

```bash
.venv/bin/imrag refresh
```

That ingests new messages, updates the search index, works through the summarization queue (it skips ahead if the model host is unreachable) and rebuilds the dashboard tables. Then:

```bash
.venv/bin/imrag serve
```

Interactive docs: `http://127.0.0.1:8765/docs`. Machine-readable schema: `http://127.0.0.1:8765/openapi.json` (generate a typed client from this).

### Develop against synthetic data

Build UI features against the generated dataset. It has 19 conversations over three years, with summaries, and no real content:

```bash
.venv/bin/imrag fixture
```

```bash
.venv/bin/imrag --synthetic refresh
```

```bash
.venv/bin/imrag --synthetic serve
```

`--synthetic` goes before the command. Real and synthetic data live in separate databases (`data/app.db` and `data/synthetic/app.db`).

## The dashboard page ("Bubbles")

**Open it on your own messages** (in the macOS Terminal app, from the repo folder):

```bash
.venv/bin/imrag serve
```

Then open `http://127.0.0.1:8765` in any browser on this Mac. Ctrl-C in the Terminal stops it. Run `.venv/bin/imrag refresh` first whenever you want new messages and summaries in it. If the model host (the PC) is asleep, Search and Ask say so and everything else still works.

**Screens** (the address bar's `#/...` part says which; Back/Forward and bookmarks work): Overview `#/`, People `#/people`, one conversation `#/c/<conv_id>?month=YYYY-MM`, Explore `#/explore/<tab>` (see "Explore endpoints"), Topics `#/topics?topic=...`, Search `#/search?q=...`, Ask `#/ask`.

**How it is built.** Plain HTML, CSS and JavaScript modules in `src/imrag/dashboard/static/`, served by the same FastAPI app as the API, so the page calls `/api/...` on its own origin. No build step, no framework, no chart library: charts are SVG drawn by `js/charts.js`. Every response for the page carries a Content-Security-Policy that allows scripts, styles, images and requests from this server only, so the browser itself blocks any outbound request. Text from messages is always inserted with `textContent`, never as HTML. Ask keeps its questions and answers in page memory only; the only thing saved in the browser is the light/dark choice.

| File | What it does |
|---|---|
| `index.html` | The shell: sidebar (bottom tab bar on phones) and an empty `<main>`. |
| `style.css` | The whole look, with dark and light colors as CSS variables. |
| `js/app.js` | Theme toggle and the router: picks a screen from the URL hash. |
| `js/api.js` | `get`/`post` to the API, error class, a small cache for data that does not change while the page is open. |
| `js/dom.js` | `h()` to build elements, number and date formatting, avatars, topic emoji. |
| `js/charts.js` | Activity wave, calendar heatmap, hour grid, reply-time lines, stacked topic bars, leaderboards, tooltips. |
| `js/ui.js` | Stat tiles, cards, notices and empty states, toggles. |
| `js/views/*.js` | One file per screen; each exports `render(main, {id, params, isCurrent})`. |

**Work on it without real data or a model host:**

```bash
.venv/bin/python scripts/dashboard_dev.py
```

That builds the synthetic dataset with scripted stand-in models in a temp folder and serves it at `http://127.0.0.1:8766` (edit a file, reload the page). `--no-summaries` shows the empty states, `--host-down` makes Search and Ask fail as if the PC is asleep.

To add a screen: write `js/views/<name>.js` with a `render` function, add a route in `js/app.js` and a link in `index.html`. If it needs data the API does not have, add an endpoint (see "The tables behind the API").

## Conventions

- Timestamps (`*_ts`) are Unix seconds, UTC. Format them in the timezone the API reports.
- Days (`YYYY-MM-DD`), months (`YYYY-MM`), weekdays and hours are already in the display timezone, given by `timezone` in `/api/overview` (an IANA name).
- `dow` is 0 for Monday through 6 for Sunday.
- "Messages" means text and attachment messages. Tapbacks, app bubbles (game invites, payments), stickers and system rows are not counted.
- `sent` is yours; `received` is everyone else's. `my_name` in `/api/overview` is the label used for you in citations ("Me").
- A conversation is one person (all their numbers and emails merged) or one group chat. `conv_id` is stable across refreshes unless a contact is renamed.
- Errors are JSON `{"detail": "..."}`. 422 means a bad parameter; 404 an unknown conversation; 503 means something is not ready (tables not built, index not built, model host asleep); 502 a failed model call.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Is the server up, and are the dashboard tables built. |
| `GET /api/overview?top=8` | Headline totals, summary coverage, busiest hour, most active conversations. |
| `GET /api/activity?granularity=day\|week\|month&conv_id=&start=&end=` | Sent/received over time. Weeks are labeled by their Monday. |
| `GET /api/hours?conv_id=` | Weekday by hour grid. Only cells with messages are returned; treat missing cells as zero. |
| `GET /api/response-times?conv_id=&min_replies=20&limit=50` | Reply-time medians and 90th percentiles for direct conversations. With `conv_id`: the all-time row, then one row per month. |
| `GET /api/conversations?kind=&q=&sort=messages\|recent&limit=&offset=` | Conversation cards. |
| `GET /api/conversations/{conv_id}` | One conversation: card, monthly activity, reply times, monthly summaries, recent threads. |
| `GET /api/summaries?conv_id=&period=YYYY-MM&limit=` | Monthly summaries, newest first. |
| `GET /api/topics?granularity=month\|quarter\|year&conv_id=` | Topics over time. |
| `GET /api/threads/recent?conv_id=&limit=` | Recent exchanges with a title and a one-line summary. |
| `GET /api/search?q=&k=8` | The conversation windows most relevant to a query. No text generation. |
| `POST /api/ask` | A cited answer to a question. Slow (seconds); show a spinner. Send `history` (earlier `{question, answer}` pairs of the thread, oldest first, at most 10) to ask a follow-up; `asked` in the reply is the question that was actually searched (the follow-up rewritten to stand on its own). |
| `GET /api/media?conv_id=&kind=image\|video\|audio&year=YYYY&q=&icloud=false&limit=60&offset=` | Photos, videos and voice messages, newest first, each with its `readings` (`by`: `model` = what the vision/audio model saw or heard, `apple` = Apple Vision's text and labels, `sound` = what is said in a video). `q` matches words in the readings. Counts per kind and per year for the filters. Files only in iCloud are left out (counted in `icloud_only`) unless `icloud=true`. |
| `GET /api/media/{att_id}/thumb` | A small JPEG/PNG of a photo or a video's first frame (made once, cached under `data/cache/thumbs/`). 404 for voice messages and files not on this Mac. |
| `GET /api/media/{att_id}/file` | The attachment in a form browsers show: JPEG/PNG/GIF as is, HEIC and TIFF converted to JPEG, videos as is, voice messages as AAC (`.m4a`). Only files inside Messages' attachments folder are ever served. |

Definitions the UI should state somewhere, because the numbers depend on them:

- **Reply time**: the gap between someone's message and the other person's next message, counted only when it is under 24 hours, in one-to-one conversations. Group chats have no reply times.
- **Streak**: consecutive calendar days with at least one message.
- **Topics**: each summarized conversation-month is tagged with 1 to 4 topics from a fixed list, and its message count is split evenly between them. So `messages` in `/api/topics` can be fractional, and totals cover only summarized months (see `summaries.month_summaries` vs `months_eligible` in the overview).
- **Coverage**: months with fewer than 6 messages are never summarized. `profile` on a conversation is null until all of its months are done.

## Explore endpoints

The Explore screen (`#/explore/<tab>`, files in `js/views/explore/`) is for wandering, not for looking things up. Its endpoints live in `src/imrag/dashboard/explore.py` under `/api/explore/`; the tables only they use are built by `src/imrag/dashboard/explore_build.py` as part of `imrag dashboard build`. Examples below come from `python scripts/api_examples.py --stand-in` (synthetic data, placeholder summaries), trimmed like the ones above.

| Endpoint | Purpose |
|---|---|
| `GET /api/explore/timelines?kind=&limit=12&conv_id=&peaks=3` | Messages per month for the busiest conversations (or the `conv_id`s given, repeatable), each with its peak months and their summaries. |
| `GET /api/explore/who-starts?min_starts=10&limit=100` | Who texts first after a silence, and who double-texts: every one-on-one conversation pooled per year (`overall`), and per person with their years. Table `dash_who_starts`. |
| `GET /api/explore/reply-speed?min_replies=20&limit=40` | Median and slow (90th percentile) reply times per year, both directions: everyone pooled (`overall`) and per person (people with `min_replies` replies each way, busiest first). Table `dash_reply_years` (`conv_id` 0 = pooled). |
| `GET /api/explore/closest?top=5&kind=direct\|group\|all` | Per year, your top people by messages that year, with last year's rank, who rose (`rose`: new to the top or moved up) and who left the top (`faded`, with this year's rank or null if silent). Computed from `dash_daily`, no table of its own. |
| `GET /api/explore/reactions?people=30&messages=30` | Tapbacks others put on your messages: totals, counts per kind (`labels`), who reacts most (with `my_messages`, your messages they could have reacted to, for a rate) and your most-reacted messages **with their text**. Tables `dash_reactors`, `dash_top_reacted` (ids only; the text is read at request time). |
| `GET /api/explore/words?top=15&people=40` | Words and emoji, **message-derived content**: yours against everything said to you (`me`), yours each year against your other years (`years`), and each person's one-on-one words to you against everyone's (`people`, most messages first). Each scope has its most distinctive words and emoji and its most-used emoji. Tables `dash_word_scopes`, `dash_words`. |
| `GET /api/explore/day?day=YYYY-MM-DD&windows=4` | One day: totals, the conversations active that day (busiest first), threads that touch it, that month's summary for its 3 busiest conversations, and its biggest windows **with their text** (from the search index; empty if there is no index). |
| `GET /api/explore/on-this-day?day=&years_ago=&windows=3` | The `/day` detail for the same date 1, 2 and 5 years before `day` (default today in the display timezone), or the `years_ago` given (repeatable, 1 to 30). Quiet days are included with `messages: 0`. `first_day` says how far back the messages go. **Returns window text.** |
| `GET /api/explore/biggest-days?limit=20&conv_id=` | Your days with the most messages, or the most with one conversation, biggest first: the `/day` detail without windows, plus `rank` and `ranked_messages` (what the ranking counted). Ask `/day` for a day's windows. |
| `GET /api/explore/window?chunk_id=` | One window by id **with its text**, plus `month`: that conversation's month summary, or null. 404 if the id is not in the index. |
| `GET /api/explore/surprise?min_messages=&seed=` | A random window (same fields as `/window`) with at least `min_messages` messages; by default the biggest quarter of windows. `pool` is how many qualified. `seed` makes the pick repeatable. **Returns message text.** 503 without an index, 404 if no window is that big. |
| `GET /api/explore/similar?chunk_id=&k=8&min_gap_days=60&conversation=any\|same\|other` | `source` (as `/window`) and the `k` windows closest to it in meaning (`score`: cosine similarity of their embeddings) that are at least `min_gap_days` away in time, at most one per conversation and month, from any, the same, or other conversations. Uses the vectors already in the search index, no model call (2.6 ms per query on the real 40k windows). **Returns message text.** |
| `GET /api/explore/map` | Every window as a point on a 2D map by meaning, as parallel lists (`chunk_id`, `conv_id`, `ts`, `messages`, `x`, `y`; index i is one window; x and y in 0..1 on the same scale, y up), plus `conversations` (with point counts and `has_map`), `method` (`tsne`, or `pca` for under 50 windows) and `explained` (PCA only: share of variance on each axis). Ids and coordinates only, no text: ask `/window` for a point. About 40k points on real data. Tables `dash_map`, `dash_map_source`. |
| `GET /api/explore/map/person?conv_id=` | One conversation's own map (only those with 40+ windows: `has_map` in `/map`), laid out from its windows alone: parallel lists `chunk_id`, `ts`, `messages`, `x`, `y`, `region`, plus `regions` (biggest first: label position `x`/`y`, `windows`, `from_ts`/`to_ts` holding the middle 80% of its windows, and up to 4 `words`). 404 if it has no map. **Returns words from messages** (the region names), no message text. Tables `dash_map_person`, `dash_map_regions`. |
| `GET /api/explore/rhythms?limit=15&conv_id=` | `years`: per year, your messages and messages to you by hour (`sent`, `received`, 24 each), your typical first and last text of the day (`first_min`, `last_min`: medians in minutes after 5 am, over `days` with 3+ of your messages) and the shares of your texts sent midnight to 5 am and 5 to 8 am. `silences`: the longest 30+ day gaps in one-on-one conversations with 100+ messages (who broke it, messages in the week after), with `silence_count` and `silences_broken_by_me`. `marathons`: most messages with no 20-minute pause (`mine` of them yours). `conv_id` limits silences and marathons to one conversation (up to 20 each). Tables `dash_rhythm_hours`, `dash_rhythm_years`, `dash_silences`, `dash_marathons`. |
| `GET /api/explore/word-trend?q=` | `q` is a word or phrase, or up to 4 separated by commas (each up to 40 characters; 422 otherwise). `periods` (every month, `YYYY-MM`) and `messages` (all messages per month, for rates), then per term: `total` and `mine` (messages containing it; whole words, case-insensitive; a message counts once), `months` (per period), `people` (top 8 conversations, `uses` and `mine`) and `first` (who and when it was first used; no text). Reads message text per request (0.1 s typical, 0.66 s for "the" on real data); returns counts, names and times only. |
| `GET /api/explore/word-trend/suggestions?per_year=2` | Your most distinctive words of each year (from the Words tables), as `{token, year}`, to offer as starting points. **Returns words from messages.** |
| `GET /api/explore/style?people=100` | `years`: per year, your style (`me`) and everyone's to you (`them`); `people`: one-on-one conversations with 200+ messages, biggest first, `me` and `them`. Each side: `messages`, `avg_chars` (per message with text), `per_turn` (messages in a row before the other side answers or 6 hours pass), `question_share`, `link_share`, `long_share` (200+ characters), `photos`, `videos`, `voice`. Counts only. Table `dash_style`. |
| `GET /api/explore/year?year=YYYY` | One year on one page (default: the latest; `years` lists them all): `totals` and `previous` (messages, sent, received, active days, conversations), top 5 `people` with `last_rank`, `new_people` (first message ever that year), `biggest_day` (with who), `months`, `rhythm` (typical first and last text, late-night share), your `style` that year, `my_starts`/`their_starts`, your distinctive `words` and `emoji`, top `topics`, the year's longest `marathon`, and `moments`: the first highlight of each top person's busiest summarised month. No table of its own; read from the other Explore tables per request. **Returns summary text and words from messages.** |

Definitions:

- **Peak month**: one of a conversation's busiest months, at least 3 months away from any busier peak, so each peak is a separate chapter. `summary` is null when that month is not summarized (yet).
- **Start**: the first message after at least 6 hours of silence in a one-on-one conversation. **Double text**: a message sent at least 30 minutes after your own previous one with no reply in between (and under 6 hours, or it is a start). Bursts of quick messages are neither.
- **Reply speed by year**: the same reply definition as `/api/response-times` (next message from the other side within 24 hours), counted in the year the reply was sent, so a person's yearly counts add up to their all-time count.
- **Reactions** count only tapbacks still showing (a removed one is gone). A label is the tapback kind (`love`, `like`, `dislike`, `laugh`, `emphasize`, `question`, `sticker`) or, for an emoji tapback, the emoji itself.
- **Words and emoji** come from text messages only (no app bubbles or attachments; tapbacks are not messages). Words are lowercased letters (inner apostrophes kept, links and numbers skipped, at least 2 letters); emoji variants and skin tones count as one. **Distinctive** = the log-odds z-score with the pooled counts as prior (`src/imrag/dashboard/words.py`); only z ≥ 1.96 is listed. `top_emoji` is by count, whatever its z. A year or person with fewer than 500 words is left out.
- **A window** is one chunk of the search index (a stretch of one conversation, about 90 minutes or 1,200 characters). Its `text` is the indexed text: a `Chat with ...` header line, then one `Sender: text` line per message; the Search screen's `bubbles()` turns it into chat bubbles. Endpoints that return windows read the index that `/api/search` uses, and say so.
- **On this day**: 29 February becomes the 28th in a non-leap year. A day's threads are those whose time span touches the day.
- **The map** is t-SNE of the search index's window vectors (openTSNE, cosine, seeded, starting from the PCA picture): each window's nearest neighbours by meaning stay near it, so who you were talking with forms islands. Distances between far-apart islands mean little. Measured against PCA and UMAP in DECISIONS.md ("Explore map layout"). Both axes share one scale, set by the 0.5th to 99.5th percentiles (strays sit on the edge). It is rebuilt only when the index changes.
- **A person's map** is t-SNE of that conversation's windows alone, split by k-means on the map into 3 to 12 regions (about the square root of windows / 10). A region's `words` are the ones with the highest log-odds z-score (as in the Words tab) against the rest of the conversation, at least 1.96, leaving out words found in more than 1 window in 5 and a short list of filler words; it can be empty.

### `GET /api/explore/timelines?limit=1`

```json
[
  {
    "conv_id": 1,
    "title": "Maya Patel",
    "kind": "direct",
    "messages": 415,
    "months": [
      {"period": "2023-01", "messages": 24},
      {"period": "2023-02", "messages": 23}
    ],
    "peaks": [
      {
        "period": "2025-03",
        "messages": 27,
        "summary": "Placeholder: two to four sentences on what was discussed this month.",
        "highlights": ["Placeholder: a specific plan, decision or fact, with its date."],
        "topics": ["plans and logistics"],
        "tone": "practical"
      }
    ]
  }
]
```

### `GET /api/explore/who-starts?limit=1`

```json
{
  "overall": [
    {"year": "2023", "my_starts": 156, "their_starts": 204, "my_double_texts": 1, "their_double_texts": 2},
    {"year": "2024", "my_starts": 133, "their_starts": 190, "my_double_texts": 5, "their_double_texts": 0}
  ],
  "people": [
    {
      "conv_id": 1, "title": "Maya Patel", "messages": 415,
      "my_starts": 68, "their_starts": 92, "my_double_texts": 1, "their_double_texts": 2,
      "years": [
        {"year": "2023", "my_starts": 26, "their_starts": 40, "my_double_texts": 0, "their_double_texts": 1}
      ]
    }
  ]
}
```

### `GET /api/explore/reply-speed?limit=1`

```json
{
  "overall": [
    {"year": "2023", "my_median_s": 89, "my_p90_s": 466, "my_replies": 309, "their_median_s": 91, "their_p90_s": 816, "their_replies": 274}
  ],
  "people": [
    {
      "conv_id": 1, "title": "Maya Patel", "messages": 415,
      "years": [
        {"year": "2023", "my_median_s": 84, "my_p90_s": 661, "my_replies": 56, "their_median_s": 107, "their_p90_s": 974, "their_replies": 50}
      ]
    }
  ]
}
```

### `GET /api/explore/closest?top=2`

```json
[
  {
    "year": "2023", "messages": 950,
    "top": [
      {"conv_id": 1, "title": "Maya Patel", "messages": 173, "rank": 1, "last_rank": null},
      {"conv_id": 3, "title": "Sam Rivera", "messages": 103, "rank": 2, "last_rank": null}
    ],
    "rose": [], "faded": []
  },
  {
    "year": "2024", "messages": 823,
    "top": [
      {"conv_id": 1, "title": "Maya Patel", "messages": 117, "rank": 1, "last_rank": 1},
      {"conv_id": 2, "title": "Jordan Lee", "messages": 116, "rank": 2, "last_rank": 3}
    ],
    "rose": [2],
    "faded": [{"conv_id": 3, "title": "Sam Rivera", "messages": 83, "rank": 3, "last_rank": 2}]
  }
]
```

### `GET /api/explore/reactions?people=1&messages=1`

```json
{
  "reactions_received": 76,
  "reactions_given": 63,
  "my_messages": 1478,
  "my_messages_reacted": 76,
  "labels": {"laugh": 15, "dislike": 14, "love": 13, "question": 12, "like": 10, "emphasize": 10, "🔥": 2},
  "people": [
    {"person_id": 1, "name": "Maya Patel", "conv_id": 1, "reactions": 14, "my_messages": 253,
     "labels": {"dislike": 5, "laugh": 3, "love": 3, "like": 2, "emphasize": 1}}
  ],
  "top_messages": [
    {"msg_id": 3324, "conv_id": 4, "conversation": "Priya Nair", "ts": 1760475387, "kind": "text",
     "text": "put the phone down", "attachment_kinds": null, "reactions": 1, "labels": {"love": 1}}
  ]
}
```

### `GET /api/explore/words?top=3&people=1`

Trimmed to two items per list.

```json
{
  "me": {
    "key": "all", "title": "You", "conv_id": null, "messages": 1429, "words": 5566, "emoji": 76,
    "distinctive_words": [{"token": "ok", "n": 75, "z": 3.31}, {"token": "nice", "n": 21, "z": 2.44}],
    "distinctive_emoji": [],
    "top_emoji": [{"token": "👍", "n": 24, "z": 1.14}, {"token": "❤️", "n": 16, "z": 0.26}]
  },
  "years": [
    {"key": "2024", "title": "2024", "conv_id": null, "messages": 476, "words": 1872, "emoji": 25,
     "distinctive_words": [{"token": "message", "n": 10, "z": 2.36}], "distinctive_emoji": [],
     "top_emoji": [{"token": "👍", "n": 7, "z": -0.31}, {"token": "❤️", "n": 6, "z": 0.27}]}
  ],
  "people": [
    {"key": "1", "title": "Maya Patel", "conv_id": 1, "messages": 209, "words": 907, "emoji": 12,
     "distinctive_words": [{"token": "message", "n": 32, "z": 4.58}, {"token": "very", "n": 36, "z": 4.35}],
     "distinctive_emoji": [],
     "top_emoji": [{"token": "❤️", "n": 3, "z": 0.37}, {"token": "👍", "n": 3, "z": 0.37}]}
  ]
}
```

### `GET /api/explore/on-this-day?day=2025-06-10&years_ago=1&windows=1`

`GET /api/explore/day` returns one of these moments without `years_ago`.

```json
{
  "day": "2025-06-10",
  "first_day": "2023-01-10",
  "moments": [
    {
      "day": "2024-06-10", "messages": 7, "sent": 2, "received": 5, "years_ago": 1,
      "people": [
        {"conv_id": 2, "title": "Jordan Lee", "kind": "direct", "messages": 4},
        {"conv_id": 18, "title": "Family", "kind": "group", "messages": 3}
      ],
      "threads": [],
      "months": [
        {"conv_id": 2, "title": "Jordan Lee", "period": "2024-06",
         "summary": "Placeholder: two to four sentences on what was discussed this month.", "tone": "playful"}
      ],
      "windows": [
        {"chunk_id": 224, "conv_id": 2, "conversation": "Jordan Lee", "start_ts": 1718043950, "end_ts": 1718044059,
         "messages": 4,
         "text": "Chat with Jordan Lee — Monday, June 10, 2024\nMe: want to see Midnight in Marfa this weekend?\nJordan: yes ive been waiting for that one\n..."}
      ]
    }
  ]
}
```

## Example responses

Generated by `python scripts/api_examples.py` from the synthetic dataset after `imrag --synthetic refresh` with the configured local models (summaries by `qwen3.5:9b`, answers and reranking by `gemma4:12b-it-qat`), with lists cut to two entries and long strings truncated. Field names, types and all the numbers are exactly what the API returns, and `/openapi.json` is the authoritative schema. Everything here is synthetic: no real messages.

### `GET /api/health`

```json
{
  "status": "ok",
  "version": "0.1.0",
  "dashboard_built": true
}
```

### `GET /api/overview?top=2`

```json
{
  "built_at": 1794890075,
  "timezone": "America/Denver",
  "my_name": "Me",
  "totals": {
    "messages": 11019,
    "sent": 4948,
    "received": 6071,
    "conversations": 19,
    "active_days": 1003,
    "longest_streak": 296,
    "first_ts": 1673310059,
    "last_ts": 1760903851
  },
  "summaries": {
    "month_summaries": 498,
    "months_eligible": 498,
    "profiles": 17,
    "threads": 5,
    "model": "qwen3.5:9b",
    "prompt_version": "v1"
  },
  "busiest_hour": {
    "dow": 2,
    "hour": 16,
    "messages": 178
  },
  "top_conversations": [
    {
      "conv_id": 1,
      "title": "Maya Patel",
      "kind": "direct",
      "members": [
        "Maya Patel"
      ],
      "messages": 1453,
      "sent": 727,
      "received": 726,
      "attachments": 104,
      "reactions_given": 23,
      "reactions_received": 32,
      "first_ts": 1673310059,
      "last_ts": 1760651181,
      "active_days": 463,
      "longest_streak": 12,
      "top_topics": [
        {
          "topic": "food",
          "messages": 237.0
        },
        {
          "topic": "relationships and dating",
          "messages": 173.0
        }
      ],
      "profile": {
        "summary": "You and Maya consistently discuss daily life topics such as traffic, weather, car issues, and shared interests like food, specifically the bread from a memorabl...",
        "recent": "In the most recent months, you discussed leaving a charger at Maya's place, missed each other due to work delays, and declined invitations because you were alre...",
        "topics": [
          "plans and logistics",
          "food"
        ]
      }
    },
    {
      "conv_id": 16,
      "title": "Roommates",
      "kind": "group",
      "members": [
        "Chris Novak",
        "Jordan Lee"
      ],
      "messages": 1140,
      "sent": 366,
      "received": 774,
      "attachments": 63,
      "reactions_given": 22,
      "reactions_received": 27,
      "first_ts": 1673374401,
      "last_ts": 1760867764,
      "active_days": 387,
      "longest_streak": 10,
      "top_topics": [
        {
          "topic": "friends and social life",
          "messages": 180.0
        },
        {
          "topic": "entertainment",
          "messages": 161.0
        }
      ],
      "profile": {
        "summary": "You and your roommates Chris Novak, Jordan Lee, and Sam Rivera consistently discuss daily life updates including grocery needs for milk and eggs, delayed flight...",
        "recent": "In the most recent months, the group coordinated movie nights where Jordan picked films, discussed rent due dates, and managed travel delays while joking about ...",
        "topics": [
          "food",
          "travel"
        ]
      }
    }
  ]
}
```

### `GET /api/activity?granularity=month&start=2024-01-01&end=2024-02-29`

```json
[
  {
    "period": "2024-01",
    "sent": 145,
    "received": 165
  },
  {
    "period": "2024-02",
    "sent": 144,
    "received": 191
  }
]
```

### `GET /api/hours?conv_id=1`

```json
[
  {
    "dow": 0,
    "hour": 0,
    "sent": 1,
    "received": 2
  },
  {
    "dow": 0,
    "hour": 1,
    "sent": 2,
    "received": 1
  }
]
```

### `GET /api/response-times?limit=2`

```json
[
  {
    "conv_id": 1,
    "title": "Maya Patel",
    "period": "all",
    "my_median_s": 103,
    "my_p90_s": 22491,
    "my_replies": 506,
    "their_median_s": 100,
    "their_p90_s": 16882,
    "their_replies": 478
  },
  {
    "conv_id": 2,
    "title": "Jordan Lee",
    "period": "all",
    "my_median_s": 96,
    "my_p90_s": 2529,
    "my_replies": 347,
    "their_median_s": 117,
    "their_p90_s": 14597,
    "their_replies": 355
  }
]
```

### `GET /api/conversations?sort=recent&limit=1`

```json
[
  {
    "conv_id": 2,
    "title": "Jordan Lee",
    "kind": "direct",
    "members": [
      "Jordan Lee"
    ],
    "messages": 1063,
    "sent": 533,
    "received": 530,
    "attachments": 85,
    "reactions_given": 27,
    "reactions_received": 26,
    "first_ts": 1673742921,
    "last_ts": 1760903851,
    "active_days": 366,
    "longest_streak": 5,
    "top_topics": [
      {
        "topic": "entertainment",
        "messages": 160.0
      },
      {
        "topic": "friends and social life",
        "messages": 137.0
      }
    ],
    "profile": {
      "summary": "You and Jordan Lee consistently discuss daily life events such as traffic delays, work schedules, rent payments, and shared interests like movies, TV finales, a...",
      "recent": "In the most recent months, you have focused on serious intentions regarding getting a dog, coordinating grocery needs for milk and eggs, and reminding each othe...",
      "topics": [
        "plans and logistics",
        "pets"
      ]
    }
  }
]
```

### `GET /api/conversations/1`

```json
{
  "conversation": {
    "conv_id": 1,
    "title": "Maya Patel",
    "kind": "direct",
    "members": [
      "Maya Patel"
    ],
    "messages": 1453,
    "sent": 727,
    "received": 726,
    "attachments": 104,
    "reactions_given": 23,
    "reactions_received": 32,
    "first_ts": 1673310059,
    "last_ts": 1760651181,
    "active_days": 463,
    "longest_streak": 12,
    "top_topics": [
      {
        "topic": "food",
        "messages": 237.0
      },
      {
        "topic": "relationships and dating",
        "messages": 173.0
      }
    ],
    "profile": {
      "summary": "You and Maya consistently discuss daily life topics such as traffic, weather, car issues, and shared interests like food, specifically the bread from a memorabl...",
      "recent": "In the most recent months, you discussed leaving a charger at Maya's place, missed each other due to work delays, and declined invitations because you were alre...",
      "topics": [
        "plans and logistics",
        "food"
      ]
    }
  },
  "activity": [
    {
      "period": "2023-01",
      "sent": 24,
      "received": 28
    },
    {
      "period": "2023-02",
      "sent": 22,
      "received": 21
    }
  ],
  "response_times": [
    {
      "conv_id": 1,
      "title": "Maya Patel",
      "period": "all",
      "my_median_s": 103,
      "my_p90_s": 22491,
      "my_replies": 506,
      "their_median_s": 100,
      "their_p90_s": 16882,
      "their_replies": 478
    },
    {
      "conv_id": 1,
      "title": "Maya Patel",
      "period": "2023-01",
      "my_median_s": 135,
      "my_p90_s": 65938,
      "my_replies": 20,
      "their_median_s": 45,
      "their_p90_s": 142,
      "their_replies": 20
    }
  ],
  "months": [
    {
      "conv_id": 1,
      "title": "Maya Patel",
      "period": "2025-10",
      "messages": 24,
      "summary": "You discussed leaving a charger at Maya's place, which she promised to bring. You exchanged messages about missing each other due to work swamps and flight dela...",
      "highlights": [
        "Maya will bring your charger from the counter on October 1.",
        "You could not meet for coffee on Sunday, October 5 due to being swamped at work."
      ],
      "topics": [
        "technology",
        "work and career"
      ],
      "tone": "warm"
    },
    {
      "conv_id": 1,
      "title": "Maya Patel",
      "period": "2025-09",
      "messages": 26,
      "summary": "You apologized for being late to an appointment on September 5 and again on September 26, while Maya confirmed she hadn't arrived yet in both instances. On Sept...",
      "highlights": [
        "You apologized for being late on Friday, September 5.",
        "You reminded Maya to call the dentist on Friday, September 12."
      ],
      "topics": [
        "work and career",
        "home and housing"
      ],
      "tone": "playful"
    }
  ],
  "threads": [
    {
      "thread_id": 1,
      "conv_id": 1,
      "conversation": "Maya Patel",
      "title": "Congrats on moving and new address",
      "summary": "Maya shared that she finally moved into her new apartment at 902 Cedar Court, apt 1F. You saved the address to send something there.",
      "start_ts": 1758485793,
      "end_ts": 1758487309,
      "messages": 6
    }
  ]
}
```

### `GET /api/summaries?conv_id=1&limit=1`

```json
[
  {
    "conv_id": 1,
    "title": "Maya Patel",
    "period": "2025-10",
    "messages": 24,
    "summary": "You discussed leaving a charger at Maya's place, which she promised to bring. You exchanged messages about missing each other due to work swamps and flight dela...",
    "highlights": [
      "Maya will bring your charger from the counter on October 1.",
      "You could not meet for coffee on Sunday, October 5 due to being swamped at work."
    ],
    "topics": [
      "technology",
      "work and career"
    ],
    "tone": "warm"
  }
]
```

### `GET /api/topics?granularity=year`

```json
[
  {
    "period": "2023",
    "topic": "entertainment",
    "messages": 449.1
  },
  {
    "period": "2023",
    "topic": "friends and social life",
    "messages": 443.7
  }
]
```

### `GET /api/threads/recent?limit=2`

```json
[
  {
    "thread_id": 5,
    "conv_id": 9,
    "conversation": "Taylor Reed",
    "title": "Birthday reminder and game discussion",
    "summary": "You asked for Taylor's birthday, which is April 28th, and confirmed you are adding it to your calendar. You also declined to discuss the game from last night.",
    "start_ts": 1758653125,
    "end_ts": 1758653743,
    "messages": 6
  },
  {
    "thread_id": 1,
    "conv_id": 1,
    "conversation": "Maya Patel",
    "title": "Congrats on moving and new address",
    "summary": "Maya shared that she finally moved into her new apartment at 902 Cedar Court, apt 1F. You saved the address to send something there.",
    "start_ts": 1758485793,
    "end_ts": 1758487309,
    "messages": 6
  }
]
```

### `GET /api/search?q=What is the code for Chris's gate?&k=1`

```json
[
  {
    "chunk_id": 6597,
    "conv_id": 8,
    "conversation": "Chris Novak",
    "start_ts": 1687022548,
    "end_ts": 1687022709,
    "messages": 3,
    "score": 1.7386,
    "text": "Chat with Chris Novak — Saturday, June 17, 2023\nMe: im outside, how do i get in\nChris: gate code is 2296, then take the stairs to the top floor\nMe: ok coming up"
  }
]
```

### `POST /api/ask`

Body: `{"question": "What is the code for Chris's gate?"}` (a follow-up adds `"history": [{"question": "...", "answer": "..."}]`)

```json
{
  "status": "answered",
  "answer": "The gate code for Chris Novak's place is 2296 (June 17, 2023).",
  "citations": [
    {
      "msg_id": 1755,
      "ts": 1687022608,
      "when": "Sat Jun 17, 2023 11:23 AM",
      "sender": "Chris Novak",
      "conversation": "Chris Novak",
      "text": "gate code is 2296, then take the stairs to the top floor"
    }
  ],
  "asked": "What is the code for Chris's gate?"
}
```

## The tables behind the API

The API is a thin read layer over these tables in `data/app.db` (schema in `src/imrag/migrations/003_dashboard.sql`). They are derived data, rebuilt in full by `imrag dashboard build`; do not write to them.

| Table | One row per | Columns |
|---|---|---|
| `dash_meta` | key | `key`, `value` (JSON): `built_at`, `timezone`, `my_name`, `totals`, `summaries` |
| `dash_daily` | day, conversation | `day`, `conv_id`, `sent`, `received` |
| `dash_hourly` | conversation, weekday, hour | `dow`, `hour`, `conv_id`, `sent`, `received` |
| `dash_response_times` | conversation, period (`all` or `YYYY-MM`) | `my_median_s`, `my_p90_s`, `my_replies`, `their_median_s`, `their_p90_s`, `their_replies` |
| `dash_conversations` | conversation | `title`, `kind`, `members` (JSON), `messages`, `sent`, `received`, `attachments`, `reactions_given`, `reactions_received`, `first_ts`, `last_ts`, `active_days`, `longest_streak`, `profile` (JSON or NULL), `top_topics` (JSON) |
| `dash_month_summaries` | conversation, month | `messages`, `summary`, `highlights` (JSON), `topics` (JSON), `tone` |
| `dash_topics` | month, topic, conversation | `messages` (REAL) |
| `dash_threads` | recent exchange | `conv_id`, `start_ts`, `end_ts`, `messages`, `title`, `summary` |

If the UI needs an aggregate the API does not offer, add an endpoint in `src/imrag/dashboard/api.py` (each is a few lines of SQL with a typed response) and a test in `tests/test_dashboard.py`, rather than querying from the UI.

## Known limitations

- **Summaries may be missing.** Monthly summaries, profiles, topics and threads exist only for what the summarization queue has finished. Design every summary-driven view with an empty state, and show coverage (`summaries` in the overview).
- **Summaries are model output.** They can be wrong or miss things. Label them as generated, and prefer linking to the underlying month over presenting them as fact. `tone` is the least reliable field.
- **Reply times are a rough signal.** They ignore whether a message needed a reply, and overnight gaps under 24 hours count.
- **`/api/ask` can be slow and can abstain.** It runs retrieval plus one local model call. `status: "not_found"` is a normal outcome, not an error. `answered_uncited` means the model gave no valid citation; show the answer with a warning.
- **`/api/search`, `/api/ask`, `/api/media` (its readings, and the files themselves), `/api/explore/reactions`, `/api/explore/day`, `/api/explore/on-this-day`, `/api/explore/window`, `/api/explore/surprise` and `/api/explore/similar` return message text, and `/api/explore/words` returns words from messages.** Everything else returns counts, titles and summaries. Keep that in mind for anything that logs API responses.
- **No authentication.** The API trusts anything on this machine. It refuses to bind to other addresses; do not put a proxy in front of it.
- **`/docs` is not offline.** FastAPI's interactive docs page loads Swagger UI from a CDN when you open it. The dashboard page does not; `/openapi.json` is local.
- **One timezone.** Days and hours use the timezone chosen when the database was first indexed. Messages sent while travelling are bucketed in that zone.
- **Contact names come from Contacts.** A number with no contact shows as the raw number in `title` and `members`. Group chats without a name are titled "Group: " plus member names.
- **Not in the data layer yet:** per-person stats inside group chats. Word and emoji frequencies are in `/api/explore/words` (distinctive and most-used only, not full counts). Reactions on your own messages are in `/api/explore/reactions`. The underlying tables (`messages`, `reactions`, `attachments` in `data/app.db`) have what is needed.
- **Tables are rebuilt, not updated.** After `imrag refresh` or `imrag dashboard build`, re-fetch; there is no change feed. `built_at` in the overview tells you when.

## What I would improve next

The current list is in the README ("What I'd improve next"). Two that are specific to this API:

- **Inline replies** are stored (`messages.reply_to_guid`) but not shown in chunk text, the answer context or the UI.
- **Per-person stats in group chats** need a new table; the data is in `messages`.
