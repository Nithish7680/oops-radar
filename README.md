# Oops Radar

> **Change a prompt, see what breaks. Before your users do.**

Oops Radar is a small tool for people who run AI agents in production. Pick the prompt, tool or knowledge-base doc you're about to change, and it shows which past conversations and eval cases would be affected, riskiest first, with the path that explains why.

Built for the **Relate by Neo4j Hackathon** (theme: *Context, connected*). Everything runs on one embedded Relate file. No server, no sign-up, no API key.

[Watch the 85-second demo](https://youtu.be/kIs__T7umZc)

---

## Contents

1. [The problem](#the-problem)
2. [Quickstart](#quickstart)
3. [What you get](#what-you-get)
4. [How it works](#how-it-works)
5. [How this project uses Relate](#how-this-project-uses-relate)
6. [Project layout](#project-layout)
7. [API](#api)
8. [Tests](#tests)
9. [Sample data](#sample-data)
10. [Tools and AI use](#tools-and-ai-use)
11. [Limits and next steps](#limits-and-next-steps)
12. [Checklist for judges](#checklist-for-judges)

---

## The problem

I build WhatsApp support agents. The scariest moment is editing something that is already live: a system prompt, a tool description, a policy document. You can't tell which past conversations would have gone differently, or which evals to re-run first, because the pieces depend on each other in chains. A prompt uses a tool, the tool is built on a policy doc, and nobody remembers the chain.

That is a graph question: *what is connected to this, through any number of steps?*

## Quickstart

Requires Python 3.10+.

```bash
./run_demo.sh
```

This creates a virtualenv, installs the requirements, rebuilds the sample graph, runs the tests and starts the app at <http://127.0.0.1:8000>. Takes about a minute.

Manual steps:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m oops_radar.seed data/oops_radar.rl   # rebuild the sample graph
python -m pytest -q                            # run the tests
uvicorn oops_radar.api:app --port 8000         # start the app
```

### Run with Docker

Use Docker with BuildKit. Docker 23 and newer use it by default. Docker 29.9.2 built and ran this image in the tests. The image needs no API key and no network at run time.

```bash
docker build -t oops-radar .
docker run --rm -p 127.0.0.1:8000:8000 oops-radar
```

Open <http://127.0.0.1:8000>.

For a stricter container, add these options. They drop all Linux capabilities and make the root file system read-only.

```bash
docker run --rm -p 127.0.0.1:8000:8000 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  oops-radar
```

To run the tests on Linux, build the `test` stage:

```bash
docker build --target test -t oops-radar:test .
```

About the image:

- The base image is `python:3.14.11-slim-trixie`. The Dockerfile pins it by digest.
- Do not use Alpine. The `relate-db` package has no musl wheel.
- The Dockerfile has three stages: `builder`, `test` and `runtime`. A normal build skips `test`.
- The final image has no compiler, no `pip` and no test tools.
- The app runs as user `app` (UID 10001). Root owns the code and the store. Nobody can write to them.
- The image holds the committed store `data/oops_radar.rl`. The app opens it in read-only mode.
- The health check calls `/api/components`, which reads the store.
- The base image and `relate-db` both have `amd64` and `arm64` builds.
- To update the base image, change the tag and the digest together in the `PYTHON_IMAGE` line of the Dockerfile.

## What you get

Choose a component in the dropdown. The page shows:

| Output | Meaning |
|---|---|
| **Chats touched** | how many past conversations used it, directly or through something built on it |
| **Handoffs and complaints** | how many of those went badly |
| **Evals to re-run** | test cases that exercise it, or were built from an affected chat |
| **Riskiest chats** | worst outcomes first, each with the graph path that explains it |

Click a dot on the radar or a chat in the list. A phone panel then shows that chat. It shows the customer message, the outcome and the component through which the change reaches that chat. The sample data holds one line of customer text for each chat, so the phone shows that line only.

Two examples from the shipped sample data:

| You change | Chats touched | Why |
|---|---|---|
| `kb_returns` (returns policy doc) | 64 of 150 | No chat uses it directly. They're reached through `issue_refund` and the refund prompt. |
| `tone_prompt` | 150 of 150 | Every chat starts from the system prompt, which is built on it. |

A flat "who uses what" table can't give you the first row. A graph traversal can.

## How it works

```mermaid
flowchart LR
    KB[kb_returns<br/>policy doc] -- DEPENDS_ON --> T[tool_issue_refund]
    KB -- DEPENDS_ON --> RP[refund_prompt]
    T -- USED --> C1((conv001<br/>escalated))
    RP -- USED --> C1
    E[ev01<br/>eval case] -- EXERCISES --> RP
    E -- REPLAYS --> C1
```

(Simplified picture of a few nodes, not a dump of the real data.) Read the arrows backwards from the thing you change: *what is built on it, which chats used those, which evals test them.*

The core is one Cypher pattern in [`oops_radar/queries.py`](oops_radar/queries.py):

```cypher
MATCH p = (changed:Component {id: $id})<-[:DEPENDS_ON*0..3]-(used:Component)<-[:USED]-(v:Conversation)
RETURN v.id, v.outcome, [n IN nodes(p) | n.id] AS path
```

`DEPENDS_ON*0..3` is the part that matters: it follows dependency chains up to three steps. The returned `path` is how each result is explained.

### Graph model

| Node | Properties | Meaning |
|---|---|---|
| `Component` | `id`, `kind`, `name` | a prompt, a tool, or a knowledge-base doc |
| `Conversation` | `id`, `topic`, `outcome`, `text` | one past customer chat |
| `EvalCase` | `id`, `name`, `expected` | a test run before shipping |

| Relationship | Meaning |
|---|---|
| `(Component)-[:DEPENDS_ON]->(Component)` | built on top of; if the target changes, this may change |
| `(Conversation)-[:USED]->(Component)` | what the agent used in that chat |
| `(EvalCase)-[:EXERCISES]->(Component)` | what the test is about |
| `(EvalCase)-[:REPLAYS]->(Conversation)` | the real chat the test came from |

Risk ranking: `escalated` (3) > `complaint` (2) > `resolved` (1), then shorter paths first.

## How this project uses Relate

- **Embedded, via Python.** `pip install relate-db`, then `import relate`. The app opens the store with `relate.connect(path, read_only=True)`.
- **Storage mode: single file.** All data is in `data/oops_radar.rl`, committed to the repo so you can inspect it without running anything. Nothing is held only in memory.
- **Why Relate fits.** It runs inside the process, so the whole tool is `pip install` and one file. Cypher variable-length paths do the dependency walking.
- **Where the data lives.** `data/oops_radar.rl`. Rebuild it any time with `python -m oops_radar.seed data/oops_radar.rl`.

To look at the file yourself with the Relate CLI:

```bash
relate --database data/oops_radar.rl --read-only --mode table \
  "MATCH (c:Component) RETURN c.id, c.kind, c.name"
```

## Project layout

```
oops-radar/
├── README.md
├── CLAUDE.md               notes for AI coding assistants working in this repo
├── LICENSE
├── Dockerfile              the app image, plus a test stage
├── .dockerignore           allow-list for the build context
├── requirements.txt        runtime packages
├── requirements-dev.txt    runtime packages, pytest and httpx
├── run_demo.sh             one-command install, test and run
├── data/
│   └── oops_radar.rl       the Relate store (committed)
├── oops_radar/
│   ├── __main__.py         command-line version: python -m oops_radar kb_returns
│   ├── seed.py             builds the sample graph, no LLM, fixed seed
│   ├── ingest.py           imports your own components, chats and evals
│   ├── queries.py          the Cypher, plus ranking in Python
│   └── api.py              FastAPI app
├── examples/               a small input set for the importer
├── static/
│   ├── index.html          single-page UI, no build step, no CDN
│   └── fonts/              Bricolage Grotesque (SIL Open Font License)
└── tests/
    ├── test_oops_radar.py
    └── test_ingest.py
```

## Command line

```bash
python -m oops_radar              # list what you can change
python -m oops_radar kb_returns  # the same answer as the web page, as text
python -m oops_radar ingest --help  # build a store from your own files
```

## Use your own data

The sample shop is a demo. To check your own prompts, tools and documents, import three plain files. The importer writes a new store. It does not change `data/oops_radar.rl`.

```bash
python -m oops_radar ingest \
  --config examples/config.json \
  --traces examples/traces.jsonl \
  --evals examples/evals.jsonl \
  --out local/mine.rl

OOPS_RADAR_DB=local/mine.rl python -m oops_radar kb_hours
OOPS_RADAR_DB=local/mine.rl uvicorn oops_radar.api:app --port 8000
```

The `examples/` folder holds a small set of files for a clinic appointment assistant. Git ignores the `local/` folder, so real chats stay out of the repo. The store keeps chat text in clear form. Do not commit it and do not put it in an image.

### The three files

`config.json` lists the components. It also lists which component depends on which.

```json
{
  "components": [
    {"id": "tone_prompt", "kind": "prompt", "name": "Tone and language rules"},
    {"id": "system_prompt", "kind": "prompt", "name": "System prompt"}
  ],
  "depends_on": [["system_prompt", "tone_prompt"]]
}
```

- `kind` is free text. The page groups components by kind.
- A `depends_on` pair is `[built on top, depended on]`. When the second one changes, the first one can change.
- `name` is optional. It defaults to the id.

`traces.jsonl` holds one past chat on each line.

```json
{"id": "c01", "topic": "refund", "outcome": "escalated", "text": "I want my money back", "used": ["system_prompt"]}
```

- `outcome` must be `escalated`, `complaint` or `resolved`. You label each chat.
- `used` lists the ids of the components that the agent used in the chat.
- `topic` and `text` are optional.

`evals.jsonl` is optional. It holds one eval case on each line.

```json
{"id": "ev1", "name": "Refund in window", "expected": "Approves the refund", "exercises": ["system_prompt"], "replays": ["c01"]}
```

- `exercises` lists the components that the eval tests.
- `replays` lists the chats that the eval came from.

### What the importer checks

- It checks all files before it writes. One bad line means that the importer writes nothing.
- It reports every problem with its file and line.
- It refuses to replace a store that exists. Add `--force` to replace it.
- It has no default output path, so it cannot replace the sample store by accident.
- The output file name must end in `.rl`.
- It writes to a temporary file and then moves it into place. A failed import does not change the old store.
- It refuses a chain of more than three dependencies, because the impact search stops there. It also refuses a cycle.
- It refuses the component id `ingest`, because that word starts the import command.
- It reads only this layout. Convert other log formats to it first.

### Use the new store in Docker

Mount the store and set `OOPS_RADAR_DB`.

```bash
docker run --rm -p 127.0.0.1:8000:8000 --read-only \
  -v "$PWD/local/mine.rl:/data/mine.rl:ro" -e OOPS_RADAR_DB=/data/mine.rl \
  oops-radar
```

Relate creates stores with mode `600`. This command works as written on Docker Desktop for Mac. On Linux, the container user (UID 10001) must read the file, so run `chmod a+r local/mine.rl` first. If the path is wrong, the container stops at start with an error.

### Mistyped store paths

A wrong `OOPS_RADAR_DB` path stops `uvicorn` at start with an error. The terminal command also stops with an error. Neither one builds sample data in its place.

## API

| Endpoint | Returns |
|---|---|
| `GET /api/components` | all components |
| `GET /api/impact/{component_id}?top=8` | counts, outcomes, evals to re-run, riskiest chats with paths |
| `GET /api/explain/{component_id}/{conversation_id}` | the shortest path from the change to one chat |

An unknown component returns `404`. Interactive docs are at `/docs`.

## Tests

```bash
python -m pytest -q
```

The core tests check properties that must always hold: the store is a real file that survives reopening, a system-level change touches every chat, a narrow change touches fewer, every explanation path starts at the changed component and ends at the chat, riskiest chats come first, and the HTTP API behaves.

The importer tests are in `tests/test_ingest.py`. They check that every input row reaches the store. They check that bad input is rejected with its file and line. They also check that a failed import leaves no half-built store.

## Sample data

Synthetic. A made-up online shop with 11 components, 150 chats and 16 eval cases, generated in [`oops_radar/seed.py`](oops_radar/seed.py) with a fixed random seed. There is no real customer data. **No API key is needed to run anything.**

## Tools and AI use

- **Relate** (`relate-db`), **FastAPI**, **uvicorn**, **pytest**, and the Bricolage Grotesque font (SIL Open Font License, bundled in `static/fonts/`).
- **AI assistance:** I had the idea and chose the graph model. I built the code with Claude Code. It wrote and revised the code at my direction, and it ran the tests and the app. The demo voiceover is an AI voice made with ElevenLabs.

## Limits and next steps

- It reads exported traces; it doesn't connect to a live agent yet.
- Dependencies are written by hand in the seed file or in `config.json`. Next step: discover them from the agent's config.
- MCP access through `relate serve` is not wired up in this version.
- Impact stops at three dependency steps (`MAX_HOPS` in `queries.py`).

## Checklist for judges

- [x] New project, started after Nov 11, 2026
- [x] Public repo with the `relate` topic
- [x] Relate runs in the code, in embedded mode
- [x] Persistent store you can inspect: `data/oops_radar.rl`
- [x] Setup and run steps above, no API key needed
- [x] Tests: `python -m pytest -q`
- [x] Demo video (1–2 min): https://youtu.be/kIs__T7umZc

## Author

Built by [Nithish7680](https://github.com/Nithish7680).

Released under the MIT License.
