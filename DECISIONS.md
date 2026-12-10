# DECISIONS

Non-obvious choices and why. Retrieval and model choices cite the eval run behind them.

**How to read the numbers.** R@k is the share of questions whose evidence message is inside the top k retrieved windows; MRR is the mean of 1/rank. Deltas come with a paired-bootstrap 95% interval; "(ns)" means the interval includes zero, so the difference could be noise. Each table says which eval set it used:

- **SYNTHETIC**: the generated fixture (257 answerable dev questions when the earlier tables were made; 291 since 2026-11-18, of which 53 are photo questions, see "Photo captions"). Good for catching broken ideas; its conversations are short and tidy, so it cannot settle fine choices.
- **PROVISIONAL**: real messages, questions drafted by a local model and not yet reviewed by me.
- **LABELED**: real messages, questions I approved by hand. Very few exist.

To re-run any comparison after installing a new model: `imrag eval experiment <name>` (add `--synthetic` for the fixture). Reports are saved under `data/eval/experiments/`.

## Overall plan: full rewrite of the Python side (2026-11-15)

The old pipeline exported chat.db to text files and re-parsed them, which threw away message ids, tapbacks, edits and attachments. Fixing that means replacing ingestion, chunking and retrieval, which is everything. (An earlier SwiftUI front end was dropped from the public copy.)

## Privacy mechanisms (enforced in code, covered by tests)

- `llm/ollama.py` is the only module that opens a network connection (`tests/test_hygiene.py` fails if another one imports a network library).
- A model host must be loopback or a private-LAN address. Hostnames are resolved and checked before use. The allowed ranges are listed explicitly; Python's `is_private` also accepts documentation and reserved ranges, so it is not used.
- Ollama can proxy "cloud" models. Those are refused by name (`-cloud`, `:cloud`) and by asking the host whether the model is remote, before any text is sent.
- Error messages and logs carry error classes and counts, never prompts or message text.
- The API binds to 127.0.0.1 and refuses to start on any other address.
- Model work runs on the GPU box on the LAN (`config.local.toml`). Early runs used the Ollama app on the Mac while the PC was unreachable; both are local. The PC's `bge-m3` has the same weight digest as the Mac's, so the index built on the Mac was accepted unchanged.

## Storage

- **Plain SQLite everywhere.** `data/app.db` holds messages and everything derived that does not depend on an embedding model. SQLite's FTS5 does keyword search.
- **Vectors are BLOBs searched with numpy.** An exact matrix product over 40k windows takes about 30 ms and needs no native extension. `sqlite-vec` is the upgrade path at roughly 10x the size.
- **One index file per (chunking settings, embedding model)** under `data/indexes/`. The file carries a manifest and refuses to open under a different config, so vectors from two models never mix. A changed weight digest under the same model name also stops the build until `--rebuild`.
- **Vectors are keyed by the hash of the chunk text.** Re-chunking after new messages re-embeds only text that actually changed. (Measured: after rebuilding the synthetic database, 3,870 chunks changed identity but only 831 needed embedding.)

## Reading chat.db

- Opened with `mode=ro` and copied with SQLite's backup API to `data/snapshots/chat.db`. The copy is consistent while Messages is running. A test asserts the source file is byte-identical afterwards.
- `attributedBody` is decoded by a small pure-Python parser instead of pyobjc, so tests run anywhere. On the real database it matched the plain text column on 6,619 of 6,620 rows where both exist, with no undecodable blobs out of 538,471.
- Contacts are read from the AddressBook SQLite files directly: no extra permission prompt beyond Full Disk Access.

## Identity

- **Messages** are keyed by Apple's `guid`, which survives a database rebuild or a move to a new Mac. chat.db ROWIDs are only the incremental watermark.
- **People**: a Contacts name, or the raw handle when no contact matches. Phone numbers match on their last ten digits.
- **Conversations** merge chat rows: direct chats per person, group chats per `chat_identifier`.
- Conversation and sender are re-derived for all messages on every run, so adding a contact later re-attributes old messages.

## Incremental ingestion

New rows by ROWID watermark, plus a look-back window (`ingest.lookback_rows`), plus any older row whose `date_edited` or `date_retracted` moved since the last run. Tested: ingesting an earlier state and then the current one equals a fresh ingest.

## What counts as a message

- **Tapbacks** are stored as add/remove events, never as messages; their rows carry text like `Loved "..."` that would duplicate the original. They are shown as annotations on the message they target.
- **App bubbles** (game moves, payments, polls, shared locations) are kind `app` even when they have text. Found on real data: thousands of game invites carried a few dozen boilerplate captions, which would have filled the index with noise. Link previews are the exception; their text is the URL the person sent.
- **Recently Deleted** messages are not ingested. Messages that vanish from chat.db are kept unless you run `ingest --prune`, because "Keep Messages: 1 year" would otherwise erase history.
- 1,190 real rows have an empty body and no attachment rows; their metadata has iCloud shared-photo keys. They stay `empty` and are not indexed.

## Chunking

- Windows are built from **speaker turns** and never split a message. A long silence always ends a window.
- The text that gets embedded starts with a header naming the chat and the local date, so who and when are searchable.
- The display timezone is fixed when the database is first indexed (`America/Denver` here) and stored in app.db. If it followed the laptop, every header would change on a trip and force a full re-embed.

**Windows vs one embedding per message** (SYNTHETIC, bge-m3 on the Mac, score fusion):

| variant | R@1 | R@5 | MRR | ΔR@5 (95% CI) | chunks |
|---|---|---|---|---|---|
| gap_window 90m/1200c | 0.879 | 0.938 | 0.904 | baseline | 4,510 |
| gap_window 30m/800c | 0.875 | 0.938 | 0.901 | +0.000 (ns) | 4,601 |
| gap_window 240m/2000c | 0.872 | 0.938 | 0.899 | +0.000 (ns) | 4,311 |
| turn_sliding 8/4 | 0.875 | 0.946 | 0.905 | +0.008 (ns) | 4,174 |
| turn_sliding 4/2 | 0.875 | 0.934 | 0.901 | -0.004 (ns) | 4,447 |
| per_message | 0.467 | 0.673 | 0.552 | -0.265 [-0.323, -0.210] | 11,019 |

Decision: windows, not per-message (the only significant difference). The window settings are tied here because synthetic exchanges are 3 to 5 messages long. **Window size is not decided**; it needs real conversations. Default stays `gap_window` 90 minutes / 1,200 characters until then.

**Window size on real messages, PROVISIONAL** (374 unreviewed dev questions, bge-m3 on the PC, 2026-11-16):

| variant | R@1 | R@5 | R@10 | MRR | ΔR@5 (95% CI) | windows |
|---|---|---|---|---|---|---|
| gap_window 90m/1200c | 0.524 | 0.725 | 0.778 | 0.612 | baseline | 40,324 |
| gap_window 240m/2000c | 0.489 | 0.671 | 0.730 | 0.571 | -0.053 [-0.086, -0.021] | 26,028 |
| gap_window 90m/1200c, short sessions merged (300c) | 0.489 | 0.693 | 0.749 | 0.579 | -0.032 [-0.059, -0.005] | 26,961 |

**Decision: keep `gap_window` 90 minutes / 1,200 characters.** Bigger windows and merging short sessions into their neighbours are both significantly worse: more text per window makes each window less specific. `min_session_chars` stays available but off. One bias to keep in mind: the candidate questions were drafted from windows of the default size, which favours the default; questions I wrote myself would not have that bias. **Smaller windows** (same 374 questions, PROVISIONAL, PC, 2026-11-16, `imrag eval experiment chunking_small`):

| variant | R@1 | R@5 | R@10 | MRR | ΔR@5 (95% CI) | ΔMRR (95% CI) | windows |
|---|---|---|---|---|---|---|---|
| gap_window 90m/1200c | 0.524 | 0.725 | 0.778 | 0.612 | baseline | baseline | 40,324 |
| gap_window 90m/800c | 0.524 | 0.711 | 0.775 | 0.604 | -0.013 [-0.040, +0.013] (ns) | -0.008 [-0.032, +0.016] (ns) | 49,334 |
| gap_window 90m/600c | 0.516 | 0.733 | 0.786 | 0.607 | +0.008 [-0.024, +0.043] (ns) | -0.005 [-0.035, +0.025] (ns) | 60,293 |
| gap_window 30m/800c | 0.489 | 0.687 | 0.754 | 0.579 | -0.037 [-0.075, -0.003] | -0.034 [-0.066, -0.004] | 61,590 |

Smaller character caps tie the default and a shorter gap is significantly worse, so the default holds from both sides. 90m/1200c also has the fewest windows of the tied options (smallest index, fastest search). The same drafting bias applies; re-run on labeled questions.

What the real data says about size (no eval, just counts): at 90m/1200c there are 40,324 windows with a median of 7 messages, and 22% of them are under 120 characters (a stray "ok" hours after anything else). 240m/2000c gives 26,028 windows; 30m/800c gives 61,590. The `min_session_chars` option exists to fold those tiny windows into their neighbours. `imrag eval experiment chunking_short` compared them (table above).

## Retrieval

### Fusion: score-aware, not rank-based

Keyword search and vector search fail on opposite questions (SYNTHETIC, by question type, R@1):

| | exact-term lookup | paraphrased "who" | paraphrased "when" |
|---|---|---|---|
| BM25 only | 1.00 | 0.56 | 0.27 |
| vector only (bge-m3) | 0.74 | 0.86 | 0.77 |

Reciprocal-rank fusion only sees ranks, so it can trade one failure for the other but not fix both. `fusion = "score"` adds the cosine similarity (min-max scaled over the candidates) to the BM25 score scaled by a **confidence** term: how far the best keyword match stands above the tenth. A rare exact term gives one window a score far above the rest (confidence near 1); a paraphrase gives flat scores (median confidence 0.3 on the synthetic "who" questions), and keyword search then barely counts.

| variant (SYNTHETIC, n=257) | R@1 | R@5 | MRR | ΔR@5 (95% CI) |
|---|---|---|---|---|
| score, bm25 weight 1.0 | 0.879 | 0.938 | 0.904 | baseline |
| score, bm25 weight 0.5 | 0.887 | 0.942 | 0.912 | +0.004 (ns) |
| score, bm25 weight 1.5 | 0.868 | 0.930 | 0.893 | -0.008 (ns) |
| rrf, equal weights, k=60 | 0.704 | 0.794 | 0.746 | -0.144 [-0.191, -0.101] |
| rrf, bm25 0.3, k=10 (best rrf found) | 0.782 | 0.891 | 0.830 | -0.047 [-0.074, -0.019] |
| vector only | 0.821 | 0.879 | 0.847 | -0.058 [-0.093, -0.027] |
| bm25 only | 0.665 | 0.716 | 0.687 | -0.222 [-0.272, -0.171] |

Decision: `fusion = "score"`, `bm25_weight = 1.0`. RRF stays in the code as the reference. To be confirmed on real questions.

**Confirmed on real messages, PROVISIONAL** (106 unreviewed dev questions, bge-m3 on the Mac, 2026-11-15):

| variant | R@1 | R@5 | MRR | ΔR@5 (95% CI) |
|---|---|---|---|---|
| score, bm25 weight 1.0 | 0.509 | 0.764 | 0.611 | baseline |
| score, bm25 weight 0.5 | 0.509 | 0.745 | 0.601 | -0.019 (ns) |
| score, bm25 weight 1.5 | 0.528 | 0.745 | 0.620 | -0.019 (ns) |
| rrf, equal weights, k=60 | 0.453 | 0.679 | 0.547 | -0.085 [-0.151, -0.019] |
| rrf, bm25 0.3, k=10 | 0.434 | 0.679 | 0.534 | -0.085 [-0.141, -0.038] |
| vector only | 0.415 | 0.670 | 0.524 | -0.094 [-0.151, -0.047] |
| bm25 only | 0.424 | 0.670 | 0.534 | -0.094 [-0.189, -0.009] |

**Same comparison on the larger real set, PROVISIONAL** (374 unreviewed dev questions, bge-m3 on the PC, 2026-11-16):

| variant | R@1 | R@5 | R@10 | MRR | ΔR@5 (95% CI) | ΔMRR (95% CI) |
|---|---|---|---|---|---|---|
| score, bm25 weight 1.0 | 0.524 | 0.725 | 0.778 | 0.612 | baseline | baseline |
| score, bm25 weight 0.5 | 0.492 | 0.695 | 0.751 | 0.579 | -0.029 [-0.048, -0.013] | -0.034 [-0.049, -0.020] |
| score, bm25 weight 1.5 | 0.535 | 0.735 | 0.781 | 0.622 | +0.011 [-0.005, +0.029] (ns) | +0.010 [+0.001, +0.019] |
| rrf, equal weights, k=60 | 0.473 | 0.671 | 0.762 | 0.559 | -0.053 [-0.094, -0.016] | -0.053 [-0.082, -0.022] |
| rrf, bm25 0.3, k=10 | 0.439 | 0.610 | 0.698 | 0.518 | -0.115 [-0.150, -0.083] | -0.094 [-0.120, -0.067] |
| vector only | 0.420 | 0.604 | 0.676 | 0.505 | -0.120 [-0.152, -0.088] | -0.107 [-0.135, -0.082] |
| bm25 only | 0.484 | 0.698 | 0.781 | 0.579 | -0.027 [-0.072, +0.019] (ns) | -0.034 [-0.073, +0.006] (ns) |

With more questions the picture sharpens: score fusion is still best, rank fusion and vector-only are clearly worse, and keyword-only is within noise of the hybrid. Keyword weight 1.5 is marginally better than 1.0 here (MRR only) and marginally worse on synthetic, so the default stays 1.0; the `fusion_weights` experiment (1.0 to 3.0) exists to settle it once questions are labeled. One caution about this set: the questions were drafted by a model that tends to reuse words from the messages, which flatters keyword search.

**Keyword weight above 1.0** (`fusion_weights` experiment, PC, 2026-11-16). The two eval sets pull in opposite directions:

| bm25 weight | real, PROVISIONAL (n=374): R@5 / MRR | Δ vs 1.0 | SYNTHETIC (n=257): R@5 / MRR | Δ vs 1.0 |
|---|---|---|---|---|
| 1.0 | 0.725 / 0.612 | baseline | 0.938 / 0.904 | baseline |
| 1.5 | 0.735 / 0.622 | R@5 ns, MRR +0.010 | 0.930 / 0.893 | R@5 ns, MRR -0.011 |
| 2.0 | 0.738 / 0.636 | R@5 ns, MRR +0.024 | 0.926 / 0.881 | R@5 ns, MRR -0.022 |
| 3.0 | 0.762 / 0.644 | R@5 +0.037, MRR +0.032 | 0.907 / 0.870 | R@5 -0.031, MRR -0.034 |

(Every delta shown as a number is significant; "ns" means the interval includes zero.)

**Decision: keep 1.0.** A higher weight helps the real set by about as much as it hurts the synthetic one, and each set is biased in a known direction: the real questions were drafted by a model that reuses words from the messages (which flatters keyword search), and the synthetic questions were deliberately paraphrased (which penalises it). Neither says what my own questions look like. This is the first thing to re-run once I have labeled questions: `imrag eval experiment fusion_weights`. If my questions behave like the provisional set, 3.0 is worth about 4 points of R@5.

On the first 106 questions: keyword search is much stronger on real questions than on the synthetic paraphrases (it ties vector-only), and score fusion adds about 9 points of R@5 over either alone. 22 of 106 questions miss the top 10; they sit in very large conversations (median 1,130 windows against 208 for hits), i.e. right chat, wrong moment.

### Who/when filters

Names and dates in the question are parsed without a model (`retrieval/query.py`). A date in a question can mean when something happens rather than when it was discussed, so a hard filter is risky.

| variant (SYNTHETIC, n=257) | R@5 | MRR | ΔMRR (95% CI) |
|---|---|---|---|
| soft boost 0.25 | 0.938 | 0.904 | baseline |
| soft boost 0.1 | 0.934 | 0.902 | -0.001 (ns) |
| soft boost 0.5 | 0.938 | 0.904 | +0.000 (ns) |
| off | 0.934 | 0.895 | -0.009 [-0.017, -0.002] |
| hard filter | 0.942 | 0.908 | +0.004 (ns) |

Decision: `query_filters = "soft"`. It is slightly better than off and cannot exclude the right window the way a hard filter can.

PROVISIONAL on real messages (same 106 questions): soft 0.25 R@5 0.764 / MRR 0.611; off 0.764 / 0.592 (MRR -0.019 [-0.040, -0.002]); hard 0.726 / 0.583 (R@5 -0.038 [-0.075, -0.009]). The hard filter does exclude right answers on real data; soft stays.

On the larger real set (374 unreviewed dev questions, PC, 2026-11-16): soft 0.25 R@5 0.725 / MRR 0.612; soft 0.1 identical; off 0.727 / 0.610 (ns); soft 0.5 0.706 / 0.598 (R@5 -0.019 [-0.035, -0.005]); hard 0.663 / 0.571 (R@5 -0.061 [-0.088, -0.040]). So on real questions the soft boost neither helps nor hurts at 0.25, a stronger boost starts to hurt, and a hard filter is clearly wrong. `soft` at 0.25 stays: it costs nothing here and helps the dated questions in the synthetic set.

### Reranking

Two rerankers are implemented in `retrieval/rerank.py`, and reranking is **off**:

- `listwise`: one call to a chat model with the top 20 excerpts.
- `decision`: Ollama's newer decision models (0.40.9+, e.g. `d3:4b`) return a probability instead of text; each excerpt is scored separately. The request shape comes from the model's library page. Verified against the PC's Ollama 0.40.16 on 2026-11-16 with made-up sentences: 0.995 for the one containing the answer, 0.002 for the others.

**Measured on real messages, PROVISIONAL** (374 unreviewed dev questions, top 20 fused candidates reranked, PC, 2026-11-16):

| variant | R@1 | R@5 | R@10 | MRR | ΔR@5 (95% CI) | ΔMRR (95% CI) | time per question |
|---|---|---|---|---|---|---|---|
| no rerank | 0.524 | 0.725 | 0.778 | 0.612 | baseline | baseline | 0.11 s |
| listwise, `qwen3.5:9b` | 0.658 | 0.767 | 0.799 | 0.705 | +0.043 [+0.016, +0.070] | +0.093 [+0.063, +0.124] | 1.3 s |
| decision, `d3:4b` | 0.652 | 0.778 | 0.805 | 0.708 | +0.053 [+0.019, +0.086] | +0.096 [+0.056, +0.134] | 1.9 s |

**Decision: turn reranking on, `listwise`.** Both rerankers move the right window to the top far more often (R@1 from 0.52 to 0.65) and the gain is significant on R@5 and MRR. The two are tied with each other, so the simpler one wins: `listwise` is one call to the chat model that answering already needs, with no extra model in VRAM and no dependence on a new Ollama endpoint. It adds about 1.2 seconds per question, which is small next to generating the answer.

**Which model reranks** (same 374 questions, PROVISIONAL, PC, 2026-11-16, `data/reports/pc_rerank_gemma.txt`):

| listwise reranker | R@1 | R@5 | R@10 | MRR | ΔR@5 vs no rerank (95% CI) | ΔMRR vs no rerank (95% CI) | time per question |
|---|---|---|---|---|---|---|---|
| `qwen3.5:9b` | 0.658 | 0.767 | 0.799 | 0.705 | +0.043 [+0.016, +0.070] | +0.093 [+0.063, +0.124] | 1.3 s |
| `gemma4:12b-it-qat` | 0.676 | 0.778 | 0.810 | 0.722 | +0.053 [+0.024, +0.086] | +0.110 [+0.079, +0.142] | 2.0 s |

**Decision: `gemma4:12b-it-qat` reranks.** It is at least as good as `qwen3.5:9b` on every metric (higher point estimates, overlapping intervals), and it is already the answer model. One chat model for both steps means the PC never unloads one 7 GB model to load another in the middle of a question; that swap costs more than the 0.7 s gemma adds here. This also removes the worry below that the reranker shares a model family with the question drafter.

Two notes. The questions were drafted by the same model family that does the listwise reranking, which could flatter it; the decision model is unrelated and shows the same gain, so the effect is real. And R@10 barely moves because only the top 20 fused candidates are reranked; `retrieval.rerank_candidates` is the knob if a higher ceiling is wanted (more candidates, more time).

## Embedding model

| variant (SYNTHETIC, n=257, Mac) | R@1 | R@5 | MRR | ΔR@5 (95% CI) |
|---|---|---|---|---|
| bge-m3 (1024 dims) | 0.879 | 0.938 | 0.904 | baseline |
| nomic-embed-text (768 dims) | 0.891 | 0.961 | 0.921 | +0.023 [-0.008, +0.054] (ns) |

PROVISIONAL on real messages (374 unreviewed dev questions, 40,324 windows, score fusion, on the PC, 2026-11-16):

| variant | R@1 | R@5 | R@10 | MRR | ΔR@5 (95% CI) | index speed |
|---|---|---|---|---|---|---|
| bge-m3 (567M, 1024 dims) | 0.524 | 0.725 | 0.778 | 0.612 | baseline | about 60-85 windows/s |
| qwen3-embedding:4b (2560 dims) | 0.535 | 0.722 | 0.765 | 0.618 | -0.003 [-0.037, +0.032] (ns) | 40/s |
| nomic-embed-text (137M, 768 dims) | 0.524 | 0.714 | 0.781 | 0.604 | -0.011 [-0.043, +0.024] (ns) | about 58/s on the Mac |
| snowflake-arctic-embed2 (568M) | 0.500 | 0.701 | 0.759 | 0.593 | -0.024 [-0.056, +0.008] (ns) | 86/s |
| embeddinggemma-2:570m | 0.476 | 0.666 | 0.725 | 0.560 | -0.059 [-0.096, -0.021] | |
| qwen3-embedding:0.6b | 0.460 | 0.660 | 0.727 | 0.548 | -0.064 [-0.102, -0.027] | 78/s |

**Decision: `bge-m3`.** Nothing beats it. A model seven times its size (`qwen3-embedding:4b`) only ties it, and the two newest small models are significantly worse on this data. It is also multilingual, small enough to sit in VRAM next to a chat model, and its index already exists. `nomic-embed-text` is statistically tied and is the choice if the embedder ever has to run on the Mac.

**Follow-up, the two loose ends** (same PROVISIONAL questions, n=372 after the 2026-11-18 refresh, PC):

| variant | R@1 | R@5 | R@10 | MRR | ΔR@5 (95% CI) | ΔMRR (95% CI) |
|---|---|---|---|---|---|---|
| bge-m3 | 0.521 | 0.723 | 0.777 | 0.610 | baseline | baseline |
| qwen3-embedding:8b (4096 dims) | 0.559 | 0.737 | 0.782 | 0.635 | +0.013 [-0.024, +0.048] (ns) | +0.025 [-0.007, +0.057] (ns) |
| embeddinggemma-2:570m, no prefixes | 0.417 | 0.621 | 0.688 | 0.510 | -0.102 [-0.140, -0.067] | -0.101 [-0.133, -0.068] |

`bge-m3` stays. The 8B model is the best point estimate so far but not significantly better, and it costs a lot: it embedded at about 4 windows/s (2.5 hours for the history against about 10 minutes) and needs about 5 GB of VRAM next to the chat model. The prefixes were not what hurt `embeddinggemma-2`: without them it is even worse. Both loose ends are closed; the AUTO-REVIEWED re-run below checks whether the 8B gap holds on cleaner questions.

## Answering

- The model sees messages rebuilt from the retrieved windows, each with a number, a local time and a speaker. It must return the numbers it relied on. Citations that are not in the context are dropped, so a citation always points at a real message.
- "Not found" is a first-class result: nothing retrieved, or the model says the excerpts do not state the answer. An answer with no valid citation is returned but flagged (`answered_uncited`).
- Structured output (a JSON schema passed to Ollama) is used for answers, proposals, judging and summaries.

### Answer model

Same retrieval for all three (default settings, no reranking), on the PC, 2026-11-16.

SYNTHETIC, exact grading by key phrases (150 sampled questions: 143 answerable, 7 with no answer):

| model | correct | wrong answer | abstained | correct when evidence was retrieved | cited messages that are evidence | s/question |
|---|---|---|---|---|---|---|
| qwen3.5:9b | 0.762 | 0 of 143 | 0.238 | 0.796 | 0.96 | 0.85 |
| gemma4:12b-it-qat | 0.902 | 5 of 143 | 0.063 | 0.942 | 0.89 | 4.9 |
| ministral-3:14b | 0.909 | 3 of 143 | 0.070 | 0.949 | 0.76 | 1.8 |

All three answered "not found" on all 7 unanswerable questions (too few to rank them on that).

PROVISIONAL, real messages, graded by a local judge model (`qwen3.5:9b`), 100 sampled unreviewed questions, evidence retrieved in the top 8 for 74 of them:

| model | correct | answered but judged wrong | abstained | correct when evidence was retrieved | cited messages that are evidence |
|---|---|---|---|---|---|
| qwen3.5:9b | 0.39 | 9 | 0.52 | 0.53 | 0.76 |
| gemma4:12b-it-qat | 0.61 | 15 | 0.24 | 0.81 | 0.68 |
| ministral-3:14b | 0.59 | 25 | 0.16 | 0.77 | 0.57 |

**Decision: `gemma4:12b-it-qat` answers.** `qwen3.5:9b` is too cautious for this job: it abstains on half of the real questions, including 38% of those where the evidence was in front of it. The two larger models are close on accuracy, and the difference between them is what happens on the questions they should not answer: `ministral-3:14b` gives 25 answers the judge marks wrong against 15, and cites more messages that are not evidence. For an app whose rule is "say so instead of guessing", fewer wrong answers wins over speed.

Costs and caveats: gemma is the slowest of the three (about 5 s per question without a judge in the loop). The real-data timings in that run (15 s) are inflated because the PC cannot hold two chat models at once and swapped the answer model with the judge on every question. The judge is itself a local model, and the questions are unreviewed, so the real-data accuracies are rough; the ordering agrees with the exactly-graded synthetic run except between the top two, which are tied there.

### Abstention gate (`retrieval.min_vector_score`)

The gate returns "not found" without calling the model when no keyword matched and the best cosine is below a threshold. Read from the answer runs above (`best_vector_score` per question, no new model calls), 2026-11-16:

| set | questions | best cosine, answerable (min / 10th pct / median) | best cosine, no answer (min / max) |
|---|---|---|---|
| SYNTHETIC | 143 answerable, 7 not | 0.407 / 0.494 / 0.613 | 0.485 / 0.544 |
| PROVISIONAL (real) | 100 answerable, 0 not | 0.535 / 0.575 / 0.642 | none in the set |

**Decision: leave it off (0.0).** The answer model already says "not found" on all 7 unanswerable synthetic questions, so the gate cannot improve abstention; it can only save a model call. The ranges overlap: a threshold that catches even one unanswerable question (0.485) would also cut 10 of the 143 answerable synthetic ones before the model sees them, and one that catches all 7 (0.545) would cut 33. The real set has no unanswerable questions at all, so it cannot measure the benefit. Revisit once real no-answer questions exist (`imrag eval add`).

**End to end with reranking on** (`gemma4:12b-it-qat` reranks and answers; same 100 PROVISIONAL questions, same judge, PC, 2026-11-16, `data/reports/pc_real_answers_rerank_gemma.json`):

| setup | evidence in top 8 | correct | answered but judged wrong | abstained | correct when evidence was retrieved | cited messages that are evidence |
|---|---|---|---|---|---|---|
| no reranking | 74 | 0.61 | 15 | 0.24 | 0.81 | 0.68 |
| listwise reranking | 83 | 0.67 | 16 | 0.17 | 0.77 | 0.64 |

Paired difference in correct answers: +0.06, 95% CI [-0.02, +0.13] (ns on 100 questions). Reranking puts the evidence in front of the model for 9 more questions, the model answers 7 more of them, and wrong answers stay flat. This agrees with the significant retrieval gain above, so reranking stays on. The 30 s per question in this run is inflated by the judge (`qwen3.5:9b`) swapping with gemma on every question; in the app only gemma runs.

## Eval design

- Ground truth is the set of messages that state the answer (by guid), plus optional key phrases. Answers without key phrases are graded by a local judge model.
- Dev/test split is a hash of the exchange a question came from (30% test), so related questions never straddle the split and new questions never move old ones. Experiments cannot read the test split; `eval run --split test` logs every use.
- The synthetic set has two styles on purpose: paraphrased questions and exact-term lookups. With only the first, vector-only looked best and keyword search looked useless.

### AUTO-REVIEWED: a second local model checks the drafted questions (2026-11-18)

I did not want my labels alone to steer the system, and reviewing by a cloud model would send other people's messages off the machine. So a different local model (`[models.reviewer]`, `gemma4:12b-it-qat`; the questions were drafted by `qwen3.5:9b`) checks each unlabeled candidate with `imrag eval review`, in two steps: it first answers the question itself without seeing the drafted answer or the marked evidence, then goes through a checklist (specific, worth asking, supported by the marked messages, same fact as its own answer). A candidate passes only if all hold.

- Verdicts live in `data/eval/reviews.jsonl`, not in `questions.jsonl`: a labeling session that is open at the same time rewrites `questions.jsonl` on every keystroke and would erase them. Each verdict carries a fingerprint of question, answer and evidence, so editing a question while labeling voids its old verdict.
- The labeling screen does not show the verdict, so it cannot anchor my call; comparing the two later says how far the reviewer can be trusted.
- `--auto-reviewed` on `eval run` / `eval experiment` uses my approved questions plus the passed candidates, marked AUTO-REVIEWED. Still models judging models: better than PROVISIONAL, not a replacement for LABELED.

### Every decision re-checked on the AUTO-REVIEWED set (2026-11-18)

n=183 dev questions: the 175 dev candidates the reviewer passed plus my 8 approved dev questions. Full tables in `data/reports/ar_*.txt`. Same rule as everywhere: a difference counts only if its 95% interval excludes zero.

| choice | AUTO-REVIEWED result | decision |
|---|---|---|
| embedding model | `qwen3-embedding:8b` R@5 0.765 vs `bge-m3` 0.743, ns; 4b, nomic, snowflake ns; `qwen3-embedding:0.6b` significantly worse | **`bge-m3` stays** |
| window size | 240m/2000c and merged short sessions significantly worse (ΔR@5 -0.076, -0.066); 800c, 600c and a 30-minute gap ns | **90m/1200c stays** |
| fusion | score fusion beats rank fusion (-0.071), vector only (-0.142), keyword only (-0.082), all significant | **score fusion stays** |
| who/when filter | soft 0.25 vs hard -0.071, vs 0.5 -0.033 (significant); 0.1 and off ns | **soft 0.25 stays** |
| reranking | listwise: R@1 0.503 to 0.705, ΔR@5 +0.071 [+0.027, +0.120], ΔMRR +0.140 [+0.096, +0.187]; decision model tied with it | **listwise reranking stays on**, a larger gain than on PROVISIONAL |
| keyword weight | 3.0 vs 1.0: ΔR@5 +0.044 [+0.005, +0.082], ΔMRR +0.044 [+0.012, +0.077]; 1.5 and 2.0 ns on R@5 | **stays 1.0 for now**, see below |

Keyword weight: both real-data sets now favour 3.0 and the synthetic set disfavours it. The two real sets are not independent (the reviewed set is a subset of the drafted one), and the reviewer cannot remove the one bias that matters here: drafted questions tend to reuse words from the messages they came from, which flatters keyword search. With reranking on, the weight also matters less than the table suggests, because it only changes which 20 windows reach the reranker (R@10 0.798 vs 0.809, ns). Decide on questions I wrote or approved: `imrag eval experiment fusion_weights` without `--include-candidates` once there are about 50 approved dev questions.

Cleaning the questions raised retrieval only a little (R@5 0.723 PROVISIONAL to 0.743 here; R@1 after reranking 0.676 to 0.705). So the drafted set was noisy but the noise was not hiding a much better system; the reranking gain is what grew.

**End to end on AUTO-REVIEWED** (100 sampled questions, reranking on, gemma reranks and answers, judge `qwen3.5:9b`, PC, 2026-11-18, `data/reports/ar_answers.json`): 0.76 correct, 14 answered but judged wrong, 10 abstained; evidence in the top 8 for 82, and 0.90 correct when it was. About 3 s per question including reranking and judging.

Read the answer numbers with a known bias: the reviewer is `gemma4:12b-it-qat`, the same model that answers, and step 1 of the review keeps only questions it could answer from the evidence. So the passed set is tilted toward questions gemma answers well, and "0.90 correct when the evidence was retrieved" is flattering. Retrieval numbers are not tilted this way (embedding and keyword search do not involve gemma), but the answer accuracy is an upper estimate. Do not use AUTO-REVIEWED to compare answer models; use my labels, or rerun the review with a different reviewer model (`--set models.reviewer.name=... eval review --redo`).

**Reviewer vs me** (`eval review --labeled`, 18 drafted questions I labeled): of 10 the reviewer passed, I approved 8; of 14 I approved, the reviewer passed 8; of 4 I rejected, it caught 2. So what passes is mostly good, and it throws out some good questions. Too few to rely on; re-check at about 50 labels (`imrag eval stats`, the reviewer agreement line).

## Summaries

- Unit of work: one conversation, one calendar month. Long months are split into parts and merged. Conversation profiles are built from the monthly summaries, so no prompt ever needs a whole conversation.
- The cache key is kind + model + prompt version + hash of the exact prompt. Changing the model or prompt generates new results beside the old ones.
- Topics come from a fixed list (`summarize/prompts.py`), so "topics over time" has stable categories.
- Faithfulness check without reading content: count summaries that contain a multi-digit number absent from their source.

### Summarizer model

The same 80 synthetic monthly summaries for each model, on the PC, 2026-11-16 (`summarize run --sample --limit 80`, then `summarize check`). "Facts kept" counts eval facts from those months whose key phrases appear in the summary or highlights.

| model | s per summary | facts kept | summaries with a number not in the source | failed jobs |
|---|---|---|---|---|
| qwen3.5:9b | 1.84 | 23 of 27 (0.85) | 1 of 80 | 0 |
| gemma4:12b-it-qat | 2.33 | 21 of 27 (0.78) | 1 of 80 | 0 |
| ministral-3:14b | 3.14 | 21 of 27 (0.78) | 5 of 80 | 0 |

**Decision: `qwen3.5:9b` summarizes.** It is the fastest and at least as good on both checks; with 27 facts the coverage gap is two facts and proves nothing by itself. `ministral-3:14b` is out: five summaries with an unsupported number is a faithfulness problem. So the roles are split: `gemma4:12b-it-qat` answers (where qwen was too cautious) and `qwen3.5:9b` summarizes (a batch job, so the two never compete for VRAM).

Real sample, 40 random jobs with `qwen3.5:9b` on the PC: 2.6 s per call, 0 failures, 0 of 40 summaries with an unsupported number, average summary 412 characters. Estimate for the remaining 2,483 leaf jobs: 1.6 hours, plus about 485 merge and profile jobs (roughly 20 minutes), so **about 2 hours for the whole history**. The assistant never reads real summaries; `imrag summarize show` is for my own terminal.

## Photo captions (2026-11-18, milestones 1 to 5)

Built and tested on synthetic data with fake models; no real photo has been read and no caption model has been measured yet (milestone 6 needs the PC).

**Storage.**
- The `attachments` table already existed, so migration 004 adds nullable columns to it (`filename`, `transfer_state`, `on_disk`, `file_bytes`, `content_hash`, `hashed_bytes`) instead of adding a second table. Additive only, so the summary run that had app.db open was not disturbed.
- Ingest now upserts attachment rows instead of deleting and re-inserting them, so a content hash survives the look-back re-read.
- File availability is re-checked for every attachment on every ingest: one `stat` each, because an iCloud-only photo can be downloaded later. A hash is dropped only when the file is present with a different size. A file that went back to iCloud keeps its hash, and so its caption.
- `paths.attachments_home` says what `~` means in chat.db's attachment paths (`~` by default; the fixture's own `home/` for `--synthetic`).

**Queue and cache** (`captions/queue.py`, migration 005, same shape as the summary queue).
- Captions are cached by sha256 of the file + model + prompt version. The same picture forwarded to several chats is captioned once, and a new model or prompt never overwrites old captions.
- One job per image attachment (stickers left out), newest message first.
- Files not on disk are `skipped` and counted, and become pending by themselves once ingest sees them.
- Image errors fail at once, because a retry would not change them. Model errors get 3 attempts. An unreachable host is waited for.
- Status and error reports carry counts and error classes only. Image errors never include the path (filenames can be names).

**Image preparation.**
- JPEG or PNG with a long side ≤ 1024 px is sent as is.
- Anything else (HEIC, GIF, TIFF, WebP, a full-size photo) becomes a quality-85 JPEG via macOS `sips` in a temporary directory that is deleted right after.
- The size is checked first with `sips -g`, because `sips -Z 1024` also enlarges small pictures (checked: a 300 px GIF came out 1024 px wide).

**Prompt v1.**
- One sentence of description plus any readable text copied exactly, as JSON (`description`, `text`) via Ollama's structured output.
- People are described, never named or guessed.
- Stored as `<description>. Text: <text>` on one line, square brackets softened to parentheses (it sits inside `[photo: ...]`), capped at 300 characters.
- The cap is above the plan's 200 because screenshot text (wifi details, receipts) is the most useful part.

**Model role.**
- `[models.captioner]` is a placeholder (`qwen3.5:9b`, already installed, reports `vision`) until milestone 6.
- `imrag models --check` fails if the captioner lacks Ollama's `vision` capability.

**Windows** (`[chunking].captions`, off by default).
- When on, a captioned photo renders as `[photo: <caption>]` in window text, in the answer context and in summary input; uncaptioned photos keep `[photo]`.
- The caption source (`<captioner>|<prompt version>`) is part of the chunker id, so an index never mixes caption styles.
- When off, nothing is added to the chunker id or the index manifest. Existing index ids are unchanged: checked against the real `gap_window-5b3feb97__bge-m3` manifest, which holds settings only.
- Turning it on means a new index (one full re-embed) and re-summarizing the months that have captioned photos (summaries are content-keyed).

**Synthetic photos** (`fixture/photos.py`).
- 60 pictures drawn with Pillow (dev-only dependency, imported only inside that module's functions): gate code sign, receipt total, wifi screenshot, flyer date, parking spot, ticket section, chalkboard special, locker number, boarding-pass gate, number and colour of circles.
- Formats: 30 JPEG, 12 PNG, 6 GIF, 6 TIFF, 6 oversized PNG.
- Each is attached to a message that says nothing useful, and gets 1 or 2 questions: 66 questions of kind `photo`, 53 dev and 13 test.
- One picture is forwarded to a group, and four photos are iCloud-only.
- `photo_truth.json` holds the perfect caption per sha256. `--synthetic captions check` uses it to score models: values read, invented numbers.
- The photos use their own random generator. Checked against the pre-photo fixture: every earlier message row and eval question is identical; photos only add rows.
- **The SYNTHETIC eval set therefore grew** from 238 to 291 answerable dev questions. Earlier SYNTHETIC tables were on the set without photo questions, and photo messages sit in some windows, so re-running them will move the numbers a little.

**Plumbing check** (SYNTHETIC, fake models: perfect fake captioner, bag-of-words fake embedder, no reranker; this proves the wiring, not caption quality):

| | photo questions (n=66), R@5 | other questions (first 80), R@5 |
|---|---|---|
| captions off | 0.08 | 0.80 |
| captions on | 0.80 | 0.74 |

Windows barely change: the same 536 windows on the small fixture, mean length 209 → 218 characters.

The drop on other questions is real and expected. Some photos share a topic with text facts for the same person: a wifi screenshot versus a wifi password typed out, or a boarding pass versus a flight number. The caption windows then compete with the text windows. Milestone 6 must therefore report non-photo questions too, not only photo ones.

## Dashboard layer

- Tables are fully rebuilt in one transaction (2.9 s on the real data), so readers never see a partial state.
- Reply time: the first message after the other person's message, within 24 hours, direct conversations only.
- A month's messages are split evenly across its topics, so topic totals add up to message counts.

## Config

TOML with named hosts and model roles; `config.local.toml` overrides. Embedding prefixes are looked up per model name (`[embedding_profiles]`), so a model swap stays a one-line change and the right prefixes come with it.

## Dashboard UI (2026-11-18)

- **A browser page served by `imrag serve`, not a native app** (my choice, 2026-11-18). Plain HTML/CSS/JS modules in `src/imrag/dashboard/static/`, mounted after the API routes. No build step, so there is nothing to install or compile and every file can be read as-is.
- **No chart library.** The charts needed (mirrored bars, two heatmaps, two lines, stacked bars) are about 300 lines of SVG in `js/charts.js`. That beats vendoring a pinned library: no third-party code to audit or update, and every line lives in this repo. If a chart ever needs zoom or brushing, a vendored, exact-version library is the upgrade path.
- **Content-Security-Policy on every page response** (`default-src 'self'`, `connect-src 'self'`, no inline scripts or styles). The "nothing leaves the machine" rule is enforced by the browser, not just by convention. Tests check the header and that no static file references another host or uses `innerHTML`.
- **Colors were checked, not picked by eye.** Sent/received (blue/orange) and the eight topic colors pass a colorblind-separation and contrast check against both the dark and light card surfaces. Topics beyond the seven biggest share one "everything else" color rather than inventing more hues; each chart has a "show as a table" view so no number depends on color alone.
- **Fixed: concurrent requests crashed the API (500).** Newer FastAPI runs a sync dependency and the endpoint on different worker threads, and Python's sqlite3 refuses a connection used outside its creating thread. The test client sends one request at a time, so tests never saw it; a browser loading a page sends five. Each request still gets its own connection, now opened with `check_same_thread=False` (it is only ever used by one thread at a time); migrations run once when the app is created. Regression test: `test_db_connection_can_cross_threads`.
- **Developed only on synthetic data** with scripted stand-in models (`scripts/dashboard_dev.py`), never on real messages.

## Dashboard Explore (2026-11-18)

I wanted more to dig through, out of curiosity rather than specific questions. The Explore screen (`#/explore/<tab>`) adds one tab per idea. Definitions are rules of thumb, not measured; they are stated on each screen and in HANDOFF.md.

- **Peak months are at least 3 months apart.** Otherwise one busy season fills every slot and the "chapters" of a relationship disappear.
- **A conversation starts after 6 hours of silence.** Shorter would split one evening into many starts; longer would merge evening and next morning. The first message each morning then counts as a start, which matches "who reached out".
- **A double text is a second message 30+ minutes after your own, with no reply in between,** and under 6 hours (after that it is a start). Quick bursts of several messages are not double texts.
- **Reply speed by year uses the existing 24-hour reply definition** and counts a reply in the year it was sent, so yearly counts add up to the all-time ones (tested).
- **Closest by year = most messages that year**, one-on-one by default (groups are not people; `kind=all` adds them). Ties go to the lower `conv_id` so ranks are stable between builds.
- **Reactions: only tapbacks still showing count**, and "most generous" divides by your messages in conversations the person is in (minimum 50), so a busy chat does not win by volume alone. The reactor in a one-on-one chat falls back to the other person if the handle is missing.
- **New tables only where a pass over messages is needed** (`dash_who_starts`, `dash_reply_years`, `dash_reactors`, `dash_top_reacted`; migrations 006 to 008). Timelines and closest-by-year are SQL over `dash_daily` at request time. One-on-one messages are loaded once per build and shared by the builders. `build_dashboard` reports `seconds_by_part`; on the synthetic set (11,144 messages) the whole build is 0.10 s and each Explore part 0.01 s or less. **Measured on real data (2026-11-19, all 11 parts):** the whole build takes **3.9 s** (3.25 s before Explore). By part: activity 1.9, direct_load 0.32, who_starts 0.11, reply_years 0.10, reactions 0.04, words 1.40, map 0.01 (reused; 0.83 when the index changed, then 6.3 s in all). The first real run had who_starts at 0.66 and reply_years at 0.40, because each message's year came from a `datetime` per timestamp; a bisect over precomputed year starts (`YearOf`) cut those to about 0.1 each.
- **Most-reacted messages store ids, not text.** The API reads the text from `messages` at request time, so no new copy of message text exists in the dash tables.
- **Distinctive words use the weighted log-odds ratio with an informative Dirichlet prior** (Monroe, Colaresi and Quinn 2008), the pooled counts serving as the prior. Plain frequency would list "the" and "lol" for everyone; a plain ratio would crown words said three times. Only z ≥ 1.96 is listed. Scopes: your words each year against your other years, each person's one-on-one words to you against everyone's, and you against everything said to you. Others' messages in group chats are left out of the person scopes (a group is not one person's voice to you). Only short lists are stored (30 distinctive and 12 most-used per scope; 1,413 rows on real data), and years or people under 500 words are skipped. Build time on real data (rolled back, timing only): first version 2.94 s, because `sum()` over Counters copies the running total each step; collecting tokens in lists and counting once brought it to **1.48 s**, of which tokenizing 515k messages is 1.2 s.
- **Explore reads windows and vectors from the search engine's own index** (`app.state.index`), not a second copy: the real index holds 40,372 windows whose 1024-dim vectors take 157 MB and 1.4 s to load. The endpoints that use it are `async def`, like `/api/search`, so they share its SQLite connection on one thread. Where windows are optional (On this day), a missing index just means no windows. Read-only helpers on `IndexStore` (`embedded`, `chunks_overlapping`, `chunk_ids_with`) keep the index's SQL in `index/store.py`.
- **Similar moments are a dot product per request, no table.** The vectors are unit length, so one matrix-vector product gives every cosine similarity: 2.6 ms per query on the real 40,372 windows. Matches must be at least 60 days away ("other times"), and only the best window per conversation and month is kept, because overlapping windows of one busy evening would otherwise fill the list. **Surprise me** draws from the biggest quarter of windows by message count (on real data that is the windows above the 75th percentile; synthetic windows are much smaller, so a fixed threshold would leave nothing there).
- **The map is plain PCA with numpy** (eigenvectors of the 1024×1024 covariance), as asked: no UMAP or t-SNE, so no new dependency and the same picture every build (each axis's sign is fixed). Axes are scaled by their 1st to 99th percentiles so a few outliers don't squash everything else. It takes **0.87 s on the real 40,372 windows** (mostly loading the vectors), so `dash_map` is the one dash table not wiped on every build: `dash_map_source` stores a fingerprint of the index (id, window count, last id, vector count), and an unchanged index reuses the map (0.01 s). The index is opened before the build's write transaction, because opening it can write a timezone setting through a second app.db connection, which would otherwise fail with "database is locked". The page draws on a canvas (40k SVG elements would be slow); a plain scroll wheel scrolls the page, and only a pinch or ⌘-scroll zooms, so the map never traps scrolling.

## Explore map layout (2026-12-07, measured, then built)

I found the PCA map unclear and agreed to measure UMAP and t-SNE (in a throwaway environment outside the project). Measured on the REAL index (40,372 `bge-m3` windows; aggregates only). This is not a retrieval eval, so none of the SYNTHETIC/PROVISIONAL/LABELED sets apply: the score compares the map with the vectors themselves.

**Why PCA looks like one blob.** The top 2 principal components hold 10.5% of the variance (10: 30.5%, 50: 56.1%, 100: 70.3%). And 90.3% of a window's 10 nearest windows by meaning come from the same conversation (6.7% by chance), so the real structure is roughly one island per conversation; inside the biggest conversation, 35.0% of neighbours fall in the same quarter (14.5% by chance).

**Score: neighbours kept.** For a fixed random sample of windows, the share of each one's K nearest neighbours by cosine in 1024 dims that are also among its K nearest on the map. Random placement keeps K/sample (0.0025). Settings: UMAP `n_neighbors=15, min_dist=0.1`, cosine; openTSNE perplexity 30, cosine, PCA initialization (its default); seed 0. Mac CPU times.

All windows (scored on 4,000):

| method | kept@10 | kept@50 | same conversation among 10 map neighbours (truth 0.903) | seconds |
|---|---|---|---|---|
| PCA (current) | 0.042 | 0.132 | 0.473 | 0.2 |
| UMAP | 0.237 | 0.389 | 0.923 | 78.7 |
| UMAP after PCA to 50 dims | 0.231 | 0.385 | 0.911 | 24.1 |
| **t-SNE (openTSNE)** | **0.298** (95% CI 0.292 to 0.306) | **0.406** | 0.921 | 52.9 |

Biggest conversation alone (scored on 3,000 windows), the per-person map:

| method | kept@10 | kept@50 | same quarter among 10 map neighbours (truth 0.350) | seconds |
|---|---|---|---|---|
| PCA | 0.028 | 0.084 | 0.174 | 0.1 |
| UMAP | 0.140 | 0.184 | 0.262 | 5.5 |
| UMAP after PCA to 50 dims | 0.134 | 0.191 | 0.249 | 4.7 |
| **t-SNE** | **0.221** | **0.202** | **0.312** | 12.6 |

Stability (seed 0 against seed 1, share of 10 map neighbours in common): t-SNE 0.621, UMAP 0.463; t-SNE's score with seed 1 is 0.300.

**Result: t-SNE (openTSNE) wins** on every score, is faster than UMAP on the full set, more stable across seeds, and lighter: it needs scipy and scikit-learn (about 150 MB), where UMAP adds numba and llvmlite on top (about 155 MB more). openTSNE can also place new points into an existing map, so a refresh need not reshuffle it. Caveat for the UI: in t-SNE, distances *between* islands mean little; only neighbourhoods do. This reverses the earlier "plain PCA, no new dependency" choice, which was mine; I said yes on 2026-12-07.

**Built (2026-12-07).** `openTSNE` is a dependency (it brings scipy and scikit-learn). What changed and why:

- **Neighbour search `exact`.** The comparison above ran where pynndescent happened to be installed (UMAP brings it), and openTSNE uses it when present. In the project, without it, openTSNE fell back to Annoy, and the full map took **494 s**. Two fixes measured on the same 4,000-window sample: `neighbors="exact"` (scikit-learn brute force, cosine) kept@10 **0.302 in 51.8 s**; PCA to 50 dims then Annoy kept@10 0.289 in 34.9 s. Exact wins on the score, needs no extra code, and adding pynndescent would bring back numba.
- **Equal scale on both axes** (0.5th to 99.5th percentiles), not PCA's per-axis stretch: t-SNE distances mean the same in every direction, so the page keeps the box's shape when it zooms.
- **Per-person maps** for every conversation with 40+ windows, t-SNE of each one's windows alone. Perplexity is capped at (n - 1) / 3 for small ones; under 50 windows falls back to PCA.
- **Regions**: k-means on the map (the regions are what the eye sees), 3 to 12 per person (round(sqrt(windows / 10))), numbered biggest first. Named by the log-odds z-score against the rest of that conversation (z ≥ 1.96, as in the Words tab). Two filters, added after the first look on synthetic data showed "the · was · me": words in more than 20% of the conversation's windows, and a short list of English filler and texting words (`FILLER_WORDS`; only for region names). Measured on real data (counts only): 312 regions; 157 with 4 words, 79 with 1 to 3, 76 with none (3,674 windows, under 10%), which show only their years.
- **Island names** on the everyone map are placed in the browser, at the densest cell of a 40×40 grid of that person's dots, biggest people first; a label that would overlap one already drawn is skipped, so zooming in shows more names.
- **Timings on real data**: map part of `dashboard build` **135 s** when the index changed (about 52 s for everyone, about 80 s for the 57 people); 5.5 s for the whole build when it has not (the map is reused). Peak memory about 1 GB. Any `imrag refresh` that adds windows pays the 135 s.

## Explore: Rhythms (2026-12-07)

I wanted more new information in Explore. Rules of thumb, not measured; stated on the screen and in HANDOFF.md.

- **A night runs until 5 am.** A text at 1 am is the end of the evening before, so "your last text of the day" can be after midnight and the hour grid runs 5 am to 4 am. Typical first and last texts are medians over days with at least 3 of your messages; the screen's highlights only use years with 20+ such days.
- **A silence is 30+ days without a message** in a one-on-one conversation with at least 100 messages (smaller ones are mostly gaps). Whoever sends the next message broke it; `week_after` counts the messages in the 7 days from there, so "picked back up" and "quiet again" can be told apart.
- **A marathon is a run with no pause of 20 minutes or more**, ranked by messages (by duration, a slow trickle would win). Each conversation's top 20 are kept, so the list can be filtered by person.
- Hours by year come from `messages` directly (`dash_hourly` has no year). One pass over all text and attachment messages: **under a second on real data**.

## Explore: Word trends (2026-12-07)

- **No new table.** A LIKE scan narrows the messages, then a regular expression keeps whole-word, case-insensitive matches (so "art" does not count "party"; emoji match anywhere). On real data: 0.1 s for a typical word, 0.66 s for "the", so an FTS table over messages (a second copy of all text) would not pay for itself.
- **A message counts once** however many times it uses the word; "per 1,000 messages" divides by that month's messages so busy months don't win by volume.
- **Curly apostrophes** (iPhones type them) are made straight on both sides; the LIKE uses the longest piece of the term without an apostrophe or space. LIKE folds case for ASCII only, so a capitalised non-ASCII word can be missed by the narrowing step; accepted.
- **Up to 4 terms**, compared on one chart. Suggestions are each year's most distinctive words of yours, already computed for the Words tab.

## Explore: Style (2026-12-07)

- **One pass over all messages into one table** (`dash_style`, scope year or person, side me or them, plain counters), so every average is a ratio the API computes and nothing is stored twice. 1.09 s on real data (7 years, 38 people).
- **A turn** is a run of messages from one side; the other side answering, a 6-hour silence (the "new conversation" gap used by Who starts) or another conversation ends it. "In a row" is messages per turn.
- **People need 200+ messages in all**, and the page also wants 50 from each side before ranking anyone, so a two-message burst doesn't top a board.
- **Questions** are texts with a "?" anywhere; **links** contain http(s):// or www.; **long texts** are 200+ characters. Photos, videos and voice notes count attachments, not messages.
- **Texting twins** rank people by |log(your length / theirs)|, so half and double count as equally far apart.

## Explore: Year in review (2026-12-07)

- **No table of its own.** It reads what the other tabs already built (`dash_daily`, `dash_who_starts`, `dash_rhythm_years`, `dash_style`, `dash_words`, `dash_topics`, `dash_marathons`, `dash_month_summaries`) for one year, per request. 16 to 18 ms per year on real data, so caching would not pay for itself.
- **"New people"** are conversations whose very first message falls in that year, not people who are new to the top 5; the top 5 already shows rank changes with `last_rank`.
- **Moments** are the first highlight of each top person's busiest summarised month that year (or the summary's first sentence when it has no highlights), so the page tells the year's story without a model call.
- **It is the first Explore tab**, since it is the most "open and enjoy" of them. With 16 tabs, the tab list on a phone is one row you swipe sideways, scrolled to the current tab.

## Media, and review without hand labels (2026-12-08, planned)

- **All media in** (2026-12-08): photos, videos and voice messages.
- **Two readers per photo, both kept:** Apple Vision on the Mac (literal OCR text with confidences, labels, face and person counts; part of macOS, no download, no network) and a vision model on the PC (description and context). Apple's OCR is the stronger reader of clean printed text and rarely invents; a vision model reads hard text better and understands the scene but can invent words. So the window text carries both, and Apple's reading is the reference for scoring the models on real photos (text recall, invented text by OCR-confidence bucket, objects, invented people), next to exact scores on synthetic photos and retrieval. COCO stays optional.
- **No human labeling** (my call, 2026-12-08). A jury of three local judges from different families (the drafter never judges its own drafts) after mechanical grounding checks, calibrated on planted bad questions with synthetic data, replaces it. Not as good as my own judgement; the calibration says how close.

## Photo readers measured (2026-12-08, SYNTHETIC, PC + Mac)

The 60 synthetic photos with known values (signs, receipts, codes, counts), `captions check` against truth, and the photo questions on the dev split (`eval experiment captions --kind photo`, n=53):

| reader | values read | captions with invented numbers | s/photo | photo questions R@1 with captions (without: 0.00) |
|---|---:|---:|---:|---:|
| Apple Vision (Mac, `backend = "apple"`) | **0.981** | 0 | **0.10** | not run (see photo_readers) |
| `gemma4:12b-it-qat` (PC) | 0.909 | **0** | 0.82 | 1.00 |
| `qwen3.5:9b` (PC) | 0.909 | 1 | 0.84 | 1.00 |
| `ministral-3:14b` (PC) | 0.909 | 0 | 1.14 | 1.00 |

- The synthetic photos are too easy to separate the three vision models on retrieval (all 1.00). By my call, no further model bake-off: **`gemma4:12b-it-qat` is the captioner** (no invented numbers, fastest, already loaded as the answer model).
- **Apple's OCR reads text better than any of them** (98% against 91%) and invents nothing, at a tenth of a second on the Mac. So photos carry both readings: `[captions].also = ["apple-vision|v1"]` adds Apple's text and labels after the vision model's description. `eval experiment photo_readers` compares none / vision / Apple / both.
- Apple's text recognizer hung once inside macOS on a real photo, so it now runs in a helper process with 30 s per picture.

## Jury calibration (2026-12-08, SYNTHETIC)

`imrag --synthetic eval jury --calibrate 40`: 40 good synthetic questions and 40 copies broken on purpose, judges `gemma4:12b-it-qat` + `ministral-3:14b`, 423 s on the PC.

| case | n | result | caught by the mechanical checks alone |
|---|---:|---:|---:|
| good questions passed | 40 | 0.80 | 1 wrongly flagged |
| wrong answer caught | 10 | 1.00 | 10 |
| wrong evidence caught | 10 | 1.00 | 10 |
| vague question caught | 10 | 1.00 | 0 (the judges) |
| "last week" without a date caught | 10 | 0.80 | 8 |

Broken questions caught overall: **0.95**, the target. The jury is strict: it drops about 1 in 5 good questions, which costs set size, not trust. The two "last week" copies it let through already named a date in the question, so they are not really ambiguous. Caveat: broken copies made on purpose are easier to spot than a model's honest mistakes, so 0.95 is an upper estimate for real drafts.

## Jury on real drafts, first half (2026-12-08, PC)

257 of the 494 drafted questions reviewed (halved to save time): **90 pass** (35%), 167 fail. In the last 160: 15 failed the mechanical checks (6 answer not in the cited messages, 4 date-relative, 3 answer inside the question, 2 numbers not in the messages), saving 30 judge calls; among the rest the commonest failures were the judges' own answer differing from the drafted one (61), not finding an answer at all (33) and unsupported (20). The judges disagreed on 36 of 160; gemma passed 74, ministral 72.

- **Speed fix:** only one judge fits in the PC's GPU, so alternating judges per question reloaded a model on every call (91 questions in about 25 minutes). The jury now runs one judge over every question, then the other: 160 questions in 236 s, so the second half costs about 6 minutes and is queued.
- Real photos read by Apple Vision on the Mac: 0.13 s each; about half had readable text, about 5% gave nothing (no confident label and no text) and were left. Photos stored only in iCloud are counted, not read.

## Videos and voice messages (2026-12-08)

- **Videos: one still frame** from macOS's Quick Look (`qlmanage -t`, about 0.3 s each on real videos), read like a photo by both readers; windows show `[video: ...]`. One frame misses what happens later in a clip; enough to make a video findable by what it shows, and cheap (398 on the Mac). More frames only if video questions show misses.
- **Voice messages: gemma4's audio input** through Ollama (the PC's `gemma4:12b-it-qat` reports `audio`), so no new model or tool: `afconvert` (built in) makes 16 kHz mono WAV in pieces of up to 30 s. On 10 synthetic sentences spoken by four macOS voices (`say`): **word error rate 0.069** (102 words, 6.6 s per clip while the PC was also captioning; some "errors" are numbers written as digits). Real voice notes convert fine (40 of 40: `.caf`, `.amr`, `.mp3`, `.m4a`; median 4.9 s long, longest 3.9 minutes). Whisper would need a new download; not worth it at this error rate.
- **Synthetic photo questions by reader** (`eval experiment photo_readers --kind photo`, n=53, SYNTHETIC): no captions R@1 0.00, Apple Vision only 0.77, vision model 1.00, both 1.00. Apple alone misses questions about colours and counts; the vision model alone reads text less exactly (above). Both it is.
- **Caption run fixes found on real photos:** about 1 photo in 10 made gemma ramble until it failed (40-60 s per attempt, three attempts), which would have made the full run take a day. Replies are now capped at 400 tokens and photos get 2 attempts: 1.3 s per item including failures, about 8% fail.
- **Videos are heard too (sound pass).** 37 of 40 real videos have a sound track (median 11.7 s, 90th percentile 54 s), so a video's sound goes through the same gemma4 audio reader and is kept as its own reading, `gemma4:12b-it-qat|sound-v1`, shown after the frame as "Said: ...". Before spending GPU time on it: synthetic silence, white noise, a melody and crowd-like noise all came back as no words (the worry was invented speech). Clips without a sound track are skipped; clips where nobody speaks add nothing to the window.
- **Real questions about media, without hand labels.** `eval propose --media` drafts questions only from windows that show a reading, and the jury now reads attachments the way the index does (before this, every such question would have failed its evidence check). These questions are drafted *from* the readings, so the gain they show for "with readings" is an upper bound; the honest test of harm stays the text questions.


## Photos gallery and follow-up questions (2026-12-09, Mac, not measured on real data)

- **Gallery (`/api/media`, `#/photos`).** Shows every reading this project makes (the vision model, Apple Vision, the videos' sound pass) whatever `[captions].also` says, because browsing is not retrieval: the eval gate for search does not apply to showing a photo next to its caption. Search in the gallery is a plain all-words match over the readings, no model. Files are served from Messages' folder only (paths outside `~/Library/Messages/Attachments` are refused, tested); HEIC/TIFF are converted with `sips`, voice messages with `afconvert` to AAC, because browsers cannot show HEIC or play `.caf`. Thumbnails are made on first view and cached under `data/cache/thumbs/` (about 30 KB each; deleting the folder is safe). Conversions run at most 4 at a time off the request threads: with 60 new thumbnails on a page, the list itself otherwise waited for them (seen in the browser on synthetic data).
- **Follow-ups (`history` on `/api/ask`).** A follow-up is rewritten by the answer model into a standalone question, which is then searched and answered as usual; the page shows the rewrite ("Searched as"). Chosen over pasting the previous question in front of the new one, because the query parser takes people and dates from the question text: "and last summer?" after a question about Denver must lose Denver's date and keep the person, which a plain join cannot do. The join is kept as the fallback when the rewrite is unusable. Cost: one extra answer-model call (about a second on the PC), only for follow-ups. **Not yet measured**: there is no follow-up eval set. If follow-ups turn out to go wrong, the next step is a handful of synthetic follow-up pairs in the eval, not a different design.
