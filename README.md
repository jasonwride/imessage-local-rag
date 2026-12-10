# imessage-local-rag

Search, question answering and a stats dashboard over my own iMessage history, running entirely on my own machines.

It's a student project. I built it to learn how retrieval-augmented generation actually behaves on messy personal data, and to see how far local models can go without sending anything to a cloud service. It works well for me, but it's not a polished product, and some choices below were measured on small or model-reviewed question sets (I say which).

![Overview: totals, awards, the conversation wave and who you text most](docs/screenshots/overview.png)

<table>
<tr>
<td><img src="docs/screenshots/ask.png" alt="Ask: an answer with the message it came from"></td>
<td><img src="docs/screenshots/photos.png" alt="Photos: what local models read from photos, videos and voice notes"></td>
</tr>
<tr>
<td><img src="docs/screenshots/explore-map.png" alt="The map: every conversation placed by meaning"></td>
<td><img src="docs/screenshots/year-review.png" alt="Year in review"></td>
</tr>
</table>

*All screenshots are from the demo's made-up dataset (`bash scripts/demo.sh`), never from real messages.*

## What it does

- **Ask questions** about past conversations ("what's the gate code at Chris's place?") and get a short answer with the exact messages it came from, or an honest "not found". Follow-up questions work.
- **Search** by meaning and by keyword at the same time.
- **Photos, videos and voice notes**: local models describe photos, read text in screenshots, and transcribe voice messages, so those become searchable too.
- **A dashboard**: who you text most, when, reply times, streaks, topics over time, monthly summaries, a map of conversations, word trends and a year in review.

## Why it's local-only

These are other people's messages as much as mine, so the hard rule is that no message text, embedding or summary leaves my network. That rule is enforced in code, not just by intention:

- One module (`src/imrag/llm/ollama.py`) is allowed to open network connections, and it refuses anything that isn't loopback or a private LAN address, and refuses Ollama's cloud-hosted models. A test (`tests/test_hygiene.py`) fails if any other module imports a network library, or if the committed config points anywhere else.
- `chat.db` is opened read-only and copied; nothing writes to it.
- Everything derived from messages lives under `data/`, which git ignores.
- The dashboard page is served with a Content-Security-Policy that lets it talk only to the local server.

The demo below uses a fully made-up dataset, so you can run everything without any real messages.

## Architecture

```mermaid
flowchart LR
    subgraph Mac["Mac"]
        chat[("chat.db<br/>(read-only copy)")] --> ingest["ingest<br/>messages, tapbacks,<br/>attachments, contacts"]
        ingest --> app[("app.db<br/>SQLite")]
        app --> chunk["chunking<br/>conversation windows"]
        chunk --> index[("index<br/>FTS5 + vectors")]
        app --> media["media readers<br/>Apple Vision on the Mac"]
        index --> retrieve["hybrid search<br/>keyword + vector,<br/>who/when filters"]
        retrieve --> answer["cited answers"]
        app --> dash["dashboard tables"]
        answer --> api["local API + dashboard<br/>127.0.0.1 only"]
        dash --> api
    end
    subgraph PC["Windows desktop with a GPU (LAN)"]
        ollama["Ollama<br/>embeddings, answers,<br/>summaries, reranking,<br/>photo + voice reading"]
    end
    chunk -. "embed" .-> ollama
    retrieve -. "rerank" .-> ollama
    answer -. "generate" .-> ollama
    media -. "describe / transcribe" .-> ollama
    app -. "summarize" .-> ollama
```

The Mac does everything that touches files and data. The heavy model work goes to Ollama on a desktop with a GPU on the same network, because a 12B model on the GPU is several times faster than on the laptop, and the laptop stays usable. Any role can run on the Mac instead; it's one line in the config.

## Tech stack

- **Python 3.12+**, standard library first: `sqlite3` (with FTS5) for storage and keyword search, `numpy` for brute-force cosine search (tens of thousands of vectors don't need a vector database).
- **Ollama** for every model. Current choices: `bge-m3` (embeddings), `gemma4:12b-it-qat` (answers, reranking, photos and voice), `qwen3.5:9b` (summaries).
- **Apple Vision** (through PyObjC, in a helper process) for text and labels in photos, on the Mac.
- **FastAPI** for the local API; the dashboard is plain HTML, CSS and JavaScript modules with no build step.
- **pytest, ruff, mypy**. Tests use fake models and the synthetic dataset: no network, no real data.

## Run the demo

Needs macOS (it uses the built-in `sips` and Quick Look for images) and Python 3.12 or newer. No Ollama, no GPU, no messages.

```bash
git clone https://github.com/<you>/imessage-local-rag.git
cd imessage-local-rag
bash scripts/demo.sh
```

Then open http://127.0.0.1:8766. The script creates `.venv`, installs the project, generates a synthetic iMessage database (made-up people, group chats, edits, tapbacks, photos and voice notes, in the real `chat.db` format), runs the whole pipeline on it with scripted stand-in models, and serves the dashboard. Summaries and answers in the demo are placeholders from those stand-ins, not real model output.

To run the tests:

```bash
.venv/bin/python -m pytest
```

## Run it on your own messages

This part needs a Mac with Messages and [Ollama](https://ollama.com) (on the Mac or another machine on your LAN).

1. Give your terminal app **Full Disk Access** (System Settings > Privacy & Security), so it can read `~/Library/Messages/chat.db` and Contacts.
2. Copy `config.local.example.toml` to `config.local.toml` and set your Ollama host. Pull the models named in `config.toml`, then check with `.venv/bin/imrag models --check`.
3. Build everything: `.venv/bin/imrag refresh` (ingest, index, summaries, dashboard tables). It's incremental and can be stopped and resumed.
4. Serve the dashboard: `.venv/bin/imrag serve`, then open http://127.0.0.1:8765.

Optional: `imrag captions run` reads photos, video frames and voice messages. `imrag --help` lists every command, and commands that print message text say so.

## Design decisions

The full log, with the tables behind each choice, is in [DECISIONS.md](DECISIONS.md). The main ones:

- **Rewrote ingestion to read `chat.db` directly.** The first version exported chats to text files and lost message ids, tapbacks, edits and attachments. Reading the database (including the `attributedBody` blobs newer macOS versions store text in) keeps all of that.
- **Chunking by conversation windows.** Messages are grouped by time gaps (a new window after 90 minutes of silence, capped at 1,200 characters). Single messages were much worse at retrieval than windows; larger windows were also worse on real questions because each one becomes less specific.
- **Hybrid search.** Keyword search (BM25) and vector search are fused by score, with soft filters for people and dates parsed from the question ("what did Sam say last spring"). Keyword search turned out to matter a lot on real messages, which are full of names, codes and slang.
- **Reranking.** A chat model reorders the top results; on reviewed questions it moved the right window to first place far more often (R@1 0.50 → 0.71).
- **Models chosen by measurement, not preference.** Each choice was compared on a dev split with confidence intervals, and a difference only counts if its interval excludes zero. For example, `bge-m3` tied an embedding model seven times its size and beat the newer small ones, so it stayed.
- **Evaluating without hand-labeling everything.** A local model drafts question/answer pairs from my messages, and a "jury" of two other local models plus mechanical checks reviews them. On a calibration set with deliberately broken questions it caught 95% of them. It's a substitute for human labels, not the same thing, and results on it are marked as such.
- **Two machines.** Data stays on the Mac; only model calls go to the GPU box, over the LAN.

## How it was built

I designed and directed this project and made the calls above, but most of the code was written with AI coding assistants (Claude Code), working in small, tested milestones. [CLAUDE.md](CLAUDE.md) is the instruction file I gave the assistant. It includes the privacy rules it had to follow, like never printing real message content into the session (it worked only from counts and from the synthetic dataset).

## What I'd improve next

- A small hand-checked question set. Most real-data numbers here come from model-drafted, model-reviewed questions, which flatters the models somewhat.
- Follow-up questions are new and not yet measured; they need their own eval questions.
- Turn the media readings on in search once the measurement confirms they don't hurt text questions.
- Group chats get per-conversation stats but not per-person stats.
- A scheduled nightly refresh, and Wake-on-LAN so the Mac can wake the GPU box when work is queued.

## License

MIT, see [LICENSE](LICENSE).
