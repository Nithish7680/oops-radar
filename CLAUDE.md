# CLAUDE.md

Guide for AI coding assistants working in this repo. Humans: start with README.md.

## What this is

Oops Radar answers "if I change this prompt, tool or doc, which past chats and eval cases are affected?" with a Cypher traversal over an embedded Relate graph stored in one file.

## Commands

```bash
python -m oops_radar.seed data/oops_radar.rl   # rebuild the sample graph
python -m pytest -q                            # run the tests (must stay green)
uvicorn oops_radar.api:app --port 8000         # run the app
./run_demo.sh                                  # all of the above
python -m oops_radar ingest --config examples/config.json --traces examples/traces.jsonl --out local/mine.rl  # build a store from your own files
docker build -t oops-radar .                   # build the image
docker build --target test -t oops-radar:test . # run the tests on Linux
docker run --rm -p 127.0.0.1:8000:8000 oops-radar # run the image
```

## Layout

- `oops_radar/seed.py`: builds the synthetic graph. Fixed seed, no LLM, no network.
- `oops_radar/queries.py`: all Cypher lives here. Ranking happens in Python.
- `oops_radar/api.py`: thin FastAPI layer. No logic beyond calling `queries`.
- `static/index.html`: one file, vanilla JS, no build step, no CDN. The radar encodes hop distance as rings and outcome as colour; keep that meaning if you restyle it.
- `oops_radar/__main__.py`: text version of the same query for the terminal. It also starts `ingest`. `OOPS_RADAR_DB` picks the store.
- `oops_radar/ingest.py`: builds a new store from the user's own files. It checks all input before it writes. The write statements it runs live in `queries.py`. `seed.py` keeps its own.
- `examples/`: a small input set. `tests/test_ingest.py` loads it, so it must stay valid.
- `data/oops_radar.rl`: the committed Relate store.
- `Dockerfile` and `.dockerignore`: the image. The stages are `builder`, `test` and `runtime`. The `.dockerignore` is an allow-list.
- `requirements.txt`: runtime packages. `requirements-dev.txt`: the same, plus pytest and httpx.

## Rules for changes

- **Keep it runnable with no API key and no network.** Judges must be able to clone and run it.
- **Never keep data only in memory.** The `.rl` file is the source of truth and must stay committed.
- **Keep Cypher in `queries.py`.** Don't scatter queries through the API layer.
- **Don't hard-code numbers in tests.** Test properties (e.g. "path starts at the changed component"), so sample data can change.
- **Rebuild the store after changing `seed.py`**, and commit the new `data/oops_radar.rl`.
- **Never commit secrets.** There are none today; keep it that way. `.env` is git-ignored.
- **Don't add dependencies lightly.** Current set: relate-db, fastapi, uvicorn, pytest, httpx.
- **Keep test packages out of `requirements.txt`.** Put them in `requirements-dev.txt`, so the image does not ship them.
- **Keep the Docker image non-root and read-only.** The app must not write to its own files. If a change adds a write path, run the container with `--read-only`, then fix the path or document a volume.
- **Change the base image tag and digest together.** Both are in the `PYTHON_IMAGE` line of the Dockerfile.
- **Keep real chats out of git and out of the image.** Write imported stores to `local/`, which git ignores.
- **Change the import format in one change.** Update `ingest.py`, `examples/`, `tests/test_ingest.py` and the README together.

## Relate notes (checked against `relate-db`)

- `relate.connect(path, read_only=False)` returns a DB-API-style connection. Use `cursor().execute(query, params_dict)` then `fetchall()`, which returns a list of dicts.
- Variable-length paths and `nodes(p)` work. Parameters use `$name`.
- Open with `read_only=True` when only reading. A missing store is not created in that mode.
- Writes persist when the connection is closed; always `close()`.

## Known gaps

- MCP (`relate serve`) is not wired up. It needs the Relate CLI, which is not a pip package.
- No live-agent ingestion yet. Data comes from `seed.py` or from files that `ingest` reads.

## How to work here (coding style)

Inspired by Karpathy's public advice on working with AI coding agents.

- **Keep it small and readable.** Prefer 20 clear lines over a clever abstraction. A reader should understand a file in one sitting.
- **Verify, don't assume.** Run the code and the tests after every change. Say what you ran and what you saw. Never claim "works" without running it.
- **Stay the bottleneck.** Read every line you add. If an assumption could be wrong (for example a Relate API detail), check it against the installed package first.
- **Small diffs.** One change per commit. Don't refactor while fixing a bug.
- **Log what matters.** Results carry the path that explains them; keep that property.

## UI rules (design taste)

The UI has one memorable element: the radar. Rings mean steps away from the change; dot colour means outcome. Everything else stays quiet.

- Keep the palette (paper `#eef2f0`, ink `#13262c`, handoff `#b3203f`, complaint `#d98e04`, resolved `#2c7a7b`) and the single bundled font.
- No card grids, no gradients, no ALL-CAPS labels, no eyebrow text above headings, no emoji.
- Sentence case. Plain words: "Re-run these evals first", not "Eval impact analysis".
- Motion only when the user acts: rings open and dots land once per selection. Respect `prefers-reduced-motion`.
- Every control needs a visible keyboard focus. Check mobile (390px wide) after any layout change; take a screenshot.

## Helper agents

Project agents live in `.claude/agents/`: `code-reviewer` (checks a diff against the rules above) and `ui-critic` (checks the page against the UI rules). Use them before a release.
