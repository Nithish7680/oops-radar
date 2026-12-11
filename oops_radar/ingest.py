"""Import your own components, chats and evals into a new Relate store.

    python -m oops_radar ingest --config config.json --traces traces.jsonl --out local/mine.rl

Three plain files go in and one store comes out (see examples/ for the formats). Everything is
checked before anything is written, so a bad file never leaves a half-built store.
The write queries live in queries.py. Every input value goes in as a $parameter.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import relate

from . import queries

MAX_ERRORS_SHOWN = 20
RESERVED_ID = "ingest"  # `python -m oops_radar ingest` is the import command, so no component may use this id


class IngestError(Exception):
    """The input was rejected. `errors` has every problem found, each naming the file and line."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        lines = errors[:MAX_ERRORS_SHOWN]
        if len(errors) > MAX_ERRORS_SHOWN:
            lines.append(f"... and {len(errors) - MAX_ERRORS_SHOWN} more")
        super().__init__("\n".join(lines))


# ---- reading and checking the input ----------------------------------------------------

def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise IngestError([f"{path}: cannot read it ({e})"]) from e


def _rows(path: Path, errors: list[str]) -> list[tuple[int, dict]]:
    """The JSON object on each non-blank line, with its line number."""
    rows = []
    # split on \n only: text may hold other line separators (such as U+2028) that JSON allows
    for n, raw in enumerate(_read(path).split("\n"), start=1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError) as e:  # bad syntax, a huge number, or nesting that is too deep
            errors.append(f"{path}, line {n}: not valid JSON ({e})")
            continue
        if not isinstance(row, dict):
            errors.append(f"{path}, line {n}: each line must be a JSON object")
            continue
        rows.append((n, row))
    return rows


def _text(row: dict, key: str, where: str, errors: list[str], default: str | None = None) -> str | None:
    """A text field. With no default the field is required and may not be empty."""
    value = row.get(key)
    if value is None:
        if default is None:
            errors.append(f"{where}: missing '{key}'")
        return default
    if not isinstance(value, str):
        errors.append(f"{where}: '{key}' must be text")
        return None
    if default is None and not value.strip():
        errors.append(f"{where}: '{key}' is empty")
        return None
    if default is None and value != value.strip():
        errors.append(f"{where}: '{key}' has spaces at the start or end")
        return None
    return value


def _ids(row: dict, key: str, known: set[str], where: str, errors: list[str], required: bool = False) -> list[str]:
    """A list of ids that must all be known and must not repeat."""
    value = row.get(key)
    if value is None:
        if required:
            errors.append(f"{where}: missing '{key}'")
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        errors.append(f"{where}: '{key}' must be a list of ids")
        return []
    seen: set[str] = set()
    for v in value:
        if v not in known:
            errors.append(f"{where}: '{key}' has unknown id {v!r}")
        elif v in seen:
            errors.append(f"{where}: '{key}' has {v!r} more than once")
        seen.add(v)
    return value


def _check_chains(path: Path, depends_on: list[tuple[str, str]], errors: list[str]) -> None:
    """Reject a cycle, and a chain longer than the impact search follows (MAX_HOPS steps)."""
    below: dict[str, list[str]] = {}
    waiting: dict[str, int] = {}  # how many components above each one are not placed yet
    for upper, lower in depends_on:
        below.setdefault(upper, []).append(lower)
        waiting[lower] = waiting.get(lower, 0) + 1
        waiting.setdefault(upper, 0)
    if not waiting:
        return
    steps = {node: 0 for node in waiting}  # the longest chain that ends at each component
    came_from: dict[str, str] = {}
    ready = [node for node, count in waiting.items() if count == 0]
    placed = 0
    while ready:
        node = ready.pop()
        placed += 1
        for lower in below.get(node, []):
            if steps[node] + 1 > steps[lower]:
                steps[lower], came_from[lower] = steps[node] + 1, node
            waiting[lower] -= 1
            if waiting[lower] == 0:
                ready.append(lower)
    if placed < len(waiting):
        errors.append(f"{path}: depends_on has a cycle, so some components depend on themselves")
        return
    end = max(steps, key=steps.get)
    if steps[end] > queries.MAX_HOPS:
        chain = [end]
        while chain[-1] in came_from:
            chain.append(came_from[chain[-1]])
        errors.append(
            f"{path}: {' -> '.join(reversed(chain))} is {steps[end]} steps long, but the impact search "
            f"follows at most {queries.MAX_HOPS} (MAX_HOPS in queries.py), so it would miss chats"
        )


def _read_config(path: Path) -> tuple[list[dict], list[tuple[str, str]]]:
    try:
        data = json.loads(_read(path))
    except (ValueError, RecursionError) as e:
        raise IngestError([f"{path}: not valid JSON ({e})"]) from e
    if not isinstance(data, dict) or not isinstance(data.get("components"), list) or not data["components"]:
        raise IngestError([f"{path}: needs a JSON object with a non-empty 'components' list"])

    errors: list[str] = []
    components: list[dict] = []
    ids: set[str] = set()
    for i, item in enumerate(data["components"], start=1):
        where = f"{path}, component {i}"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be an object with an id and a kind")
            continue
        cid = _text(item, "id", where, errors)
        if cid == RESERVED_ID:
            errors.append(f"{where}: the id {cid!r} is reserved for the import command")
            cid = None
        if cid is not None:
            where = f"{where} ({cid})"
        kind = _text(item, "kind", where, errors)
        name = _text(item, "name", where, errors, default=cid or "")
        if cid is not None and cid in ids:
            errors.append(f"{where}: duplicate id {cid!r}")
        elif cid is not None and kind is not None:
            ids.add(cid)
            components.append({"id": cid, "kind": kind, "name": name})

    depends_on: list[tuple[str, str]] = []
    pairs = data.get("depends_on", [])
    if not isinstance(pairs, list):
        errors.append(f"{path}: 'depends_on' must be a list of pairs")
        pairs = []
    for i, pair in enumerate(pairs, start=1):
        where = f"{path}, depends_on {i}"
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(p, str) for p in pair)):
            errors.append(f"{where}: must be a pair [built on top, depended on]")
            continue
        upper, lower = pair
        unknown = [p for p in pair if p not in ids]
        if unknown:
            errors.append(f"{where}: unknown component {unknown[0]!r}")
        elif upper == lower:
            errors.append(f"{where}: {upper!r} cannot be built on itself")
        elif (upper, lower) in depends_on:
            errors.append(f"{where}: {upper!r} -> {lower!r} is listed more than once")
        else:
            depends_on.append((upper, lower))

    if not errors:
        _check_chains(path, depends_on, errors)
    if errors:
        raise IngestError(errors)
    return components, depends_on


def _read_chats(path: Path, component_ids: set[str], errors: list[str]) -> tuple[list[dict], dict[str, int]]:
    chats: list[dict] = []
    first_line: dict[str, int] = {}
    for n, row in _rows(path, errors):
        where = f"{path}, line {n}"
        before = len(errors)
        cid = _text(row, "id", where, errors)
        outcome = _text(row, "outcome", where, errors)
        if outcome is not None and outcome not in queries.RISK:
            errors.append(f"{where}: 'outcome' is {outcome!r}, expected one of: {', '.join(queries.RISK)}")
        topic = _text(row, "topic", where, errors, default="other")
        text = _text(row, "text", where, errors, default="")
        used = _ids(row, "used", component_ids, where, errors, required=True)
        if cid is not None and cid in first_line:
            errors.append(f"{where}: duplicate id {cid!r} (first seen on line {first_line[cid]})")
        elif cid is not None:
            first_line[cid] = n
        if len(errors) == before:
            chats.append({"id": cid, "topic": topic, "outcome": outcome, "text": text, "used": used})
    if not first_line and not errors:
        errors.append(f"{path}: no chats found")
    return chats, first_line


def _read_evals(path: Path, component_ids: set[str], chat_ids: set[str], errors: list[str]) -> list[dict]:
    cases: list[dict] = []
    first_line: dict[str, int] = {}
    for n, row in _rows(path, errors):
        where = f"{path}, line {n}"
        before = len(errors)
        eid = _text(row, "id", where, errors)
        name = _text(row, "name", where, errors, default=eid or "")
        expected = _text(row, "expected", where, errors, default="")
        exercises = _ids(row, "exercises", component_ids, where, errors)
        replays = _ids(row, "replays", chat_ids, where, errors)
        if eid is not None and eid in first_line:
            errors.append(f"{where}: duplicate id {eid!r} (first seen on line {first_line[eid]})")
        elif eid is not None:
            first_line[eid] = n
        if len(errors) == before:
            cases.append({"id": eid, "name": name, "expected": expected, "exercises": exercises, "replays": replays})
    return cases


# ---- writing the store -----------------------------------------------------------------

def _write(out: Path, components, depends_on, chats, eval_cases) -> None:
    """Write to a temporary file, then move it into place, so a failure never touches an existing store."""
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f"{out.stem}.part{out.suffix}")  # keeps the .rl suffix that Relate needs
    part.unlink(missing_ok=True)
    try:
        conn = relate.connect(str(part))
        try:
            cur = conn.cursor()
            for c in components:
                cur.execute(queries.CREATE_COMPONENT, c)
            for upper, lower in depends_on:
                cur.execute(queries.LINK_DEPENDS_ON, {"a": upper, "b": lower})
            for chat in chats:
                cur.execute(queries.CREATE_CONVERSATION, {k: chat[k] for k in ("id", "topic", "outcome", "text")})
                for comp in chat["used"]:
                    cur.execute(queries.LINK_USED, {"v": chat["id"], "c": comp})
            for case in eval_cases:
                cur.execute(queries.CREATE_EVAL, {k: case[k] for k in ("id", "name", "expected")})
                for comp in case["exercises"]:
                    cur.execute(queries.LINK_EXERCISES, {"e": case["id"], "c": comp})
                for chat_id in case["replays"]:
                    cur.execute(queries.LINK_REPLAYS, {"e": case["id"], "v": chat_id})
        finally:
            conn.close()  # Relate writes the file when it closes
        os.replace(part, out)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def build(out, config, traces, evals=None, force: bool = False) -> dict:
    """Check the input files, then write a new store at `out`. Returns what was written."""
    out, config, traces = Path(out), Path(config), Path(traces)
    if out.suffix != ".rl":
        raise IngestError([f"{out}: the output file name must end in .rl"])
    if out.exists() and not force:
        raise IngestError([f"{out} already exists. Pass --force to replace it."])
    components, depends_on = _read_config(config)
    component_ids = {c["id"] for c in components}
    errors: list[str] = []
    chats, chat_ids = _read_chats(traces, component_ids, errors)
    eval_cases = _read_evals(Path(evals), component_ids, set(chat_ids), errors) if evals else []
    if errors:
        raise IngestError(errors)
    try:
        _write(out, components, depends_on, chats, eval_cases)
    except OSError as e:
        raise IngestError([f"{out}: cannot write the store ({e.strerror or e})"]) from e
    return {
        "components": len(components),
        "depends_on": len(depends_on),
        "conversations": len(chats),
        "eval_cases": len(eval_cases),
    }


# ---- command line ----------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m oops_radar ingest",
        description="Build a new Relate store from your own components, chats and evals.",
    )
    parser.add_argument("--config", required=True, type=Path, help="JSON file with components and depends_on")
    parser.add_argument("--traces", required=True, type=Path, help="JSONL file, one past chat per line")
    parser.add_argument("--evals", type=Path, help="optional JSONL file, one eval case per line")
    parser.add_argument("--out", required=True, type=Path, help="the new store; use a folder that git ignores")
    parser.add_argument("--force", action="store_true", help="replace the output store if it exists")
    args = parser.parse_args(argv)
    try:
        stats = build(args.out, args.config, args.traces, args.evals, args.force)
    except IngestError as e:
        print(f"Import rejected, nothing written:\n{e}", file=sys.stderr)
        return 1
    print(f"Wrote {args.out}: {stats['components']} components, "
          f"{stats['conversations']} chats, {stats['eval_cases']} evals")
    print("Use it with:")
    print(f"  OOPS_RADAR_DB={args.out} python -m oops_radar")
    print(f"  OOPS_RADAR_DB={args.out} uvicorn oops_radar.api:app --port 8000")
    return 0


if __name__ == "__main__":
    sys.exit(main())
