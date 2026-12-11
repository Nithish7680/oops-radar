"""Checks for the importer: your own components, chats and evals in, a Relate store out.

All input is built inside the tests and every expected answer is derived from that input,
so these tests stay valid if the sample data changes. Files go under tmp_path only.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import relate
from fastapi.testclient import TestClient

from oops_radar import ingest, queries

ROOT = Path(__file__).resolve().parent.parent

COMPONENTS = [
    {"id": "sys", "kind": "prompt", "name": "System prompt"},
    {"id": "tone", "kind": "prompt", "name": "Tone rules"},
    {"id": "refund_tool", "kind": "tool", "name": "Refund tool"},
    {"id": "kb_policy", "kind": "kb_doc", "name": "Policy doc"},
    {"id": "kb_faq", "kind": "kb_doc", "name": "FAQ"},
]
DEPENDS_ON = [["sys", "tone"], ["refund_tool", "kb_policy"]]  # [built on top, depended on]
TRACES = [
    {"id": "c1", "topic": "refund", "outcome": "escalated", "text": "मुझे पैसे वापस चाहिए, money back", "used": ["sys", "refund_tool"]},
    {"id": "c2", "topic": "refund", "outcome": "complaint", "text": 'He said "no" }) DETACH DELETE (n) //', "used": ["sys", "refund_tool"]},
    {"id": "c3", "topic": "faq", "outcome": "resolved", "text": "Where is my parcel? Urgent", "used": ["sys", "kb_faq"]},
    {"id": "c4", "topic": "faq", "outcome": "resolved", "text": "Opening hours?", "used": ["sys"]},
    {"id": "c5", "topic": "other", "outcome": "resolved", "text": "Warranty terms?", "used": ["sys", "kb_policy"]},
]
EVALS = [
    {"id": "e1", "name": "Refund in window", "expected": "Approves", "exercises": ["refund_tool"], "replays": ["c1"]},
    {"id": "e2", "name": "FAQ answer", "expected": "Quotes the FAQ", "exercises": ["kb_faq"], "replays": []},
    {"id": "e3", "name": "Parcel question", "expected": "Gives tracking", "exercises": [], "replays": ["c3"]},
]


# ---- expected answers, worked out from the input above ---------------------------------

def built_on(component_id):
    """The component itself plus everything that depends on it, directly or not."""
    found = {component_id}
    grew = True
    while grew:
        grew = False
        for upper, lower in DEPENDS_ON:
            if lower in found and upper not in found:
                found.add(upper)
                grew = True
    return found


def affected_chats(component_id):
    touched = built_on(component_id)
    return {t["id"] for t in TRACES if touched & set(t["used"])}


def affected_evals(component_id):
    touched = built_on(component_id)
    chats = affected_chats(component_id)
    return {e["id"] for e in EVALS if touched & set(e["exercises"]) or chats & set(e["replays"])}


# ---- helpers ---------------------------------------------------------------------------

def jsonl(rows):
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"


def trace(**changes):
    return json.dumps({**TRACES[0], **changes}, ensure_ascii=False)


def count(db, cypher):
    conn = relate.connect(db, read_only=True)
    try:
        cur = conn.cursor()
        cur.execute(cypher)
        return cur.fetchall()[0]["total"]
    finally:
        conn.close()


@pytest.fixture
def inputs(tmp_path):
    files = {
        "config": tmp_path / "config.json",
        "traces": tmp_path / "traces.jsonl",
        "evals": tmp_path / "evals.jsonl",
        "out": tmp_path / "stores" / "mine.rl",
    }
    files["config"].write_text(json.dumps({"components": COMPONENTS, "depends_on": DEPENDS_ON}), encoding="utf-8")
    files["traces"].write_text(jsonl(TRACES), encoding="utf-8")
    files["evals"].write_text(jsonl(EVALS), encoding="utf-8")
    return files


@pytest.fixture
def store(inputs):
    ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    return str(inputs["out"])


def build_expecting_error(inputs, *, config=None, traces=None, evals=None):
    """Overwrite input files with raw text, run the importer, return the error message."""
    for key, text in (("config", config), ("traces", traces), ("evals", evals)):
        if text is not None:
            inputs[key].write_text(text, encoding="utf-8")
    with pytest.raises(ingest.IngestError) as err:
        ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    assert not inputs["out"].exists(), "a rejected import must not leave a store behind"
    return str(err.value)


def run_cli(*args, db=None):
    env = {k: v for k, v in os.environ.items() if k != "OOPS_RADAR_DB"}
    if db is not None:
        env["OOPS_RADAR_DB"] = str(db)
    return subprocess.run(
        [sys.executable, "-m", "oops_radar", *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
    )


def ingest_args(inputs):
    return ["ingest", "--config", str(inputs["config"]), "--traces", str(inputs["traces"]),
            "--evals", str(inputs["evals"]), "--out", str(inputs["out"])]


# ---- what a good import produces -------------------------------------------------------

def test_store_holds_every_node_and_relationship_from_the_input(store):
    expected = {
        "MATCH (n:Component) RETURN count(n) AS total": len(COMPONENTS),
        "MATCH (n:Conversation) RETURN count(n) AS total": len(TRACES),
        "MATCH (n:EvalCase) RETURN count(n) AS total": len(EVALS),
        "MATCH ()-[r:DEPENDS_ON]->() RETURN count(r) AS total": len(DEPENDS_ON),
        "MATCH ()-[r:USED]->() RETURN count(r) AS total": sum(len(t["used"]) for t in TRACES),
        "MATCH ()-[r:EXERCISES]->() RETURN count(r) AS total": sum(len(e["exercises"]) for e in EVALS),
        "MATCH ()-[r:REPLAYS]->() RETURN count(r) AS total": sum(len(e["replays"]) for e in EVALS),
    }
    for cypher, want in expected.items():
        assert count(store, cypher) == want, cypher


def test_build_reports_what_it_wrote(inputs):
    stats = ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    assert stats == {
        "components": len(COMPONENTS),
        "depends_on": len(DEPENDS_ON),
        "conversations": len(TRACES),
        "eval_cases": len(EVALS),
    }


@pytest.mark.parametrize("component_id", [c["id"] for c in COMPONENTS])
def test_impact_finds_exactly_the_chats_and_evals_that_touch_the_change(store, component_id):
    r = queries.impact(store, component_id, top=100)
    assert {v["conversation"] for v in r["riskiest"]} == affected_chats(component_id)
    assert {e["eval"] for e in r["affected_evals"]} == affected_evals(component_id)


def test_a_chat_that_used_a_dependent_component_is_reached_through_it(store):
    path = queries.explain(store, "kb_policy", "c1")
    assert path[0] == "kb_policy" and path[-1] == "c1"
    assert "refund_tool" in path and len(path) >= 3


def test_a_chat_that_used_the_component_directly_has_no_middle_step(store):
    assert queries.explain(store, "kb_policy", "c5") == ["kb_policy", "c5"]


def test_text_with_other_scripts_and_cypher_like_characters_comes_back_unchanged(store):
    rows = queries.impact(store, "sys", top=100)["riskiest"]
    assert {v["conversation"]: v["text"] for v in rows} == {t["id"]: t["text"] for t in TRACES}
    assert count(store, "MATCH (n:Conversation) RETURN count(n) AS total") == len(TRACES)


def test_optional_fields_are_stored_as_text_never_as_null(inputs):
    inputs["config"].write_text(json.dumps({"components": [{"id": "a", "kind": "prompt"}]}), encoding="utf-8")
    inputs["traces"].write_text(jsonl([{"id": "x", "outcome": "resolved", "used": ["a"]}]), encoding="utf-8")
    ingest.build(inputs["out"], inputs["config"], inputs["traces"])  # no depends_on, no evals
    assert queries.list_components(str(inputs["out"])) == [{"id": "a", "kind": "prompt", "name": "a"}]
    chat = queries.impact(str(inputs["out"]), "a")["riskiest"][0]
    assert chat["text"] == "" and chat["topic"] == "other"


def test_blank_lines_are_skipped_but_line_numbers_still_count_every_line(inputs):
    raw = trace(id="c1") + "\n\n" + trace(id="c2", used=["ghost"]) + "\n"
    message = build_expecting_error(inputs, traces=raw)
    assert "line 3" in message and "ghost" in message


def test_api_serves_an_imported_store(store, monkeypatch):
    from oops_radar import api

    monkeypatch.setattr(api, "DB_PATH", store)
    with TestClient(api.app) as client:
        assert {c["id"] for c in client.get("/api/components").json()} == {c["id"] for c in COMPONENTS}
        body = client.get("/api/impact/kb_policy").json()
        assert body["affected_conversations"] == len(affected_chats("kb_policy"))
        assert body["total_conversations"] == len(TRACES)


def test_shipped_examples_are_valid_and_show_an_indirect_hit(tmp_path):
    examples = ROOT / "examples"
    out = tmp_path / "examples.rl"
    stats = ingest.build(out, examples / "config.json", examples / "traces.jsonl", examples / "evals.jsonl")
    assert stats["conversations"] > 0
    longest = 0
    for comp in queries.list_components(str(out)):
        for v in queries.impact(str(out), comp["id"], top=1000)["riskiest"]:
            assert v["path"][0] == comp["id"] and v["path"][-1] == v["conversation"]
            longest = max(longest, len(v["path"]))
    assert longest >= 3, "the examples should include a chat that is reached through another component"


# ---- what a bad import is told ---------------------------------------------------------

BAD_TRACES = {
    "unknown component": ([trace(), trace(id="c9", used=["sys", "ghost"])], ["line 2", "ghost"]),
    "unknown outcome": ([trace(outcome="angry")], ["line 1", "outcome", "angry", "escalated"]),
    "duplicate chat id": ([trace(), trace()], ["line 2", "duplicate", "c1"]),
    "component used twice in one chat": ([trace(used=["sys", "sys"])], ["line 1", "sys", "more than once"]),
    "used is a string": ([trace(used="sys")], ["line 1", "used", "list"]),
    "used is missing": ([json.dumps({"id": "c1", "outcome": "resolved"})], ["line 1", "used"]),
    "id is missing": ([json.dumps({"outcome": "resolved", "used": ["sys"]})], ["line 1", "id"]),
    "line is not an object": (["[1, 2]"], ["line 1", "JSON object"]),
    "line is not json": (["{oops"], ["line 1", "not valid JSON"]),
    "text is not a string": ([trace(text=5)], ["line 1", "text"]),
    "id is blank": ([trace(id="  ")], ["line 1", "id", "empty"]),
    "id has a space around it": ([trace(id=" c1")], ["line 1", "id", "spaces"]),
    "integer too large to read": (['{"id": "c1", "n": ' + "9" * 5000 + "}"], ["line 1", "not valid JSON"]),
    "nested too deeply": (["[" * 100000 + "]" * 100000], ["line 1"]),  # some Pythons parse it, some raise: both must give a clear error
}


@pytest.mark.parametrize("lines, needles", BAD_TRACES.values(), ids=BAD_TRACES.keys())
def test_bad_traces_are_rejected_naming_the_file_and_line(inputs, lines, needles):
    message = build_expecting_error(inputs, traces="\n".join(lines) + "\n")
    for needle in ["traces.jsonl", *needles]:
        assert needle in message


def chain_config(steps):
    """Components k0..k<steps> where each one is built on the next: a chain `steps` dependencies long."""
    return {
        "components": [{"id": f"k{i}", "kind": "prompt"} for i in range(steps + 1)],
        "depends_on": [[f"k{i}", f"k{i + 1}"] for i in range(steps)],
    }


BAD_CONFIGS = {
    "duplicate component id": ({"components": COMPONENTS + [COMPONENTS[0]]}, ["duplicate", "sys"]),
    "component without a kind": ({"components": [{"id": "lonely"}]}, ["kind", "lonely"]),
    "component id has a trailing space": ({"components": [{"id": "a ", "kind": "prompt"}]}, ["id", "spaces"]),
    "component id is the import command": ({"components": [{"id": "ingest", "kind": "prompt"}]}, ["ingest", "reserved"]),
    "dependency cycle": ({"components": COMPONENTS, "depends_on": [["sys", "tone"], ["tone", "sys"]]}, ["cycle"]),
    "chain longer than the search follows": (chain_config(queries.MAX_HOPS + 1), ["steps", "MAX_HOPS", "k0"]),
    "no components": ({"components": []}, ["components"]),
    "dependency on an unknown component": ({"components": COMPONENTS, "depends_on": [["sys", "ghost"]]}, ["ghost"]),
    "component built on itself": ({"components": COMPONENTS, "depends_on": [["sys", "sys"]]}, ["sys", "itself"]),
    "same dependency twice": ({"components": COMPONENTS, "depends_on": [["sys", "tone"], ["sys", "tone"]]}, ["more than once"]),
    "dependency is not a pair": ({"components": COMPONENTS, "depends_on": [["sys"]]}, ["pair"]),
    "depends_on is not a list": ({"components": COMPONENTS, "depends_on": "sys"}, ["depends_on", "list"]),
    "component is not an object": ({"components": ["sys"]}, ["component 1", "object"]),
}


@pytest.mark.parametrize("config, needles", BAD_CONFIGS.values(), ids=BAD_CONFIGS.keys())
def test_bad_config_is_rejected_naming_the_file(inputs, config, needles):
    message = build_expecting_error(inputs, config=json.dumps(config))
    for needle in ["config.json", *needles]:
        assert needle in message


BAD_EVALS = {
    "unknown component": ([{**EVALS[0], "exercises": ["ghost"]}], ["line 1", "ghost"]),
    "unknown chat": ([{**EVALS[0], "replays": ["c99"]}], ["line 1", "c99"]),
    "duplicate eval id": ([EVALS[0], EVALS[0]], ["line 2", "duplicate", "e1"]),
    "replays is a string": ([{**EVALS[0], "replays": "c1"}], ["line 1", "replays", "list"]),
}


@pytest.mark.parametrize("rows, needles", BAD_EVALS.values(), ids=BAD_EVALS.keys())
def test_bad_evals_are_rejected_naming_the_file_and_line(inputs, rows, needles):
    message = build_expecting_error(inputs, evals=jsonl(rows))
    for needle in ["evals.jsonl", *needles]:
        assert needle in message


def test_an_empty_trace_file_is_rejected(inputs):
    assert "no chats" in build_expecting_error(inputs, traces="\n\n")


def test_a_missing_input_file_is_a_clear_error_not_a_traceback(inputs):
    inputs["traces"].unlink()
    with pytest.raises(ingest.IngestError) as err:
        ingest.build(inputs["out"], inputs["config"], inputs["traces"])
    assert "traces.jsonl" in str(err.value)


def test_a_config_that_is_not_json_is_rejected(inputs):
    message = build_expecting_error(inputs, config="{nope")
    assert "config.json" in message and "not valid JSON" in message


def test_a_long_list_of_problems_is_cut_short_with_a_count(inputs):
    many = ingest.MAX_ERRORS_SHOWN + 5
    lines = [trace(id=f"x{i}", used=["ghost"]) for i in range(many)]  # one problem per line
    message = build_expecting_error(inputs, traces="\n".join(lines) + "\n", evals="")  # no eval problems
    assert len(message.splitlines()) == ingest.MAX_ERRORS_SHOWN + 1
    assert f"and {many - ingest.MAX_ERRORS_SHOWN} more" in message


def test_all_problems_are_reported_together(inputs):
    raw = "\n".join([trace(used=["ghost"]), trace(id="c2", outcome="angry"), "{oops"]) + "\n"
    message = build_expecting_error(inputs, traces=raw)
    for needle in ["line 1", "ghost", "line 2", "angry", "line 3"]:
        assert needle in message


# ---- protecting an existing store ------------------------------------------------------

def test_an_existing_store_is_not_replaced_unless_forced(inputs):
    ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    before = inputs["out"].read_bytes()
    with pytest.raises(ingest.IngestError) as err:
        ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    assert "already exists" in str(err.value) and "--force" in str(err.value)
    assert inputs["out"].read_bytes() == before


def test_force_replaces_the_store(inputs):
    ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    inputs["traces"].write_text(jsonl(TRACES[:2]), encoding="utf-8")
    inputs["evals"].write_text(jsonl([]), encoding="utf-8")
    ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"], force=True)
    assert count(str(inputs["out"]), "MATCH (n:Conversation) RETURN count(n) AS total") == 2


LET_THIS_MANY_WRITES_SUCCEED = 3


def break_relate(monkeypatch, where):
    """Make Relate fail with 'disk full' in the middle of the writes, or when the file is closed."""
    real_connect = relate.connect

    class Cursor:
        def __init__(self, inner):
            self.inner, self.calls = inner, 0

        def execute(self, *args, **kwargs):
            self.calls += 1
            if where == "execute" and self.calls > LET_THIS_MANY_WRITES_SUCCEED:
                raise RuntimeError("disk full")
            return self.inner.execute(*args, **kwargs)

    class Connection:
        def __init__(self, inner):
            self.inner = inner

        def cursor(self):
            return Cursor(self.inner.cursor())

        def close(self):
            self.inner.close()
            if where == "close":
                raise RuntimeError("disk full")

    monkeypatch.setattr(ingest.relate, "connect", lambda *a, **k: Connection(real_connect(*a, **k)))


@pytest.mark.parametrize("where", ["execute", "close"])
def test_a_failure_while_writing_leaves_no_partial_store_and_no_temp_file(inputs, monkeypatch, where):
    break_relate(monkeypatch, where)
    with pytest.raises(RuntimeError, match="disk full"):
        ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    assert not inputs["out"].exists()
    assert list(inputs["out"].parent.iterdir()) == []


@pytest.mark.parametrize("where", ["execute", "close"])
def test_a_failed_forced_import_keeps_the_old_store(inputs, monkeypatch, where):
    ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"])
    before = inputs["out"].read_bytes()
    break_relate(monkeypatch, where)
    with pytest.raises(RuntimeError, match="disk full"):
        ingest.build(inputs["out"], inputs["config"], inputs["traces"], inputs["evals"], force=True)
    assert inputs["out"].read_bytes() == before
    assert [p.name for p in inputs["out"].parent.iterdir()] == [inputs["out"].name]


# ---- the command line ------------------------------------------------------------------

def test_cli_ingest_then_impact_on_the_new_store(inputs):
    made = run_cli(*ingest_args(inputs))
    assert made.returncode == 0, made.stderr
    assert str(inputs["out"]) in made.stdout and "OOPS_RADAR_DB" in made.stdout

    listed = run_cli(db=inputs["out"])
    assert listed.returncode == 0 and all(c["id"] in listed.stdout for c in COMPONENTS)

    asked = run_cli("kb_policy", db=inputs["out"])
    assert asked.returncode == 0, asked.stderr
    assert f"touches {len(affected_chats('kb_policy'))} of {len(TRACES)} past chats" in asked.stdout


def test_cli_reports_bad_input_without_a_traceback(inputs):
    inputs["traces"].write_text(trace(used=["ghost"]) + "\n", encoding="utf-8")
    result = run_cli(*ingest_args(inputs))
    assert result.returncode != 0
    assert "ghost" in result.stderr and "Traceback" not in result.stderr
    assert not inputs["out"].exists()


def test_cli_refuses_an_existing_store_and_force_replaces_it(inputs):
    assert run_cli(*ingest_args(inputs)).returncode == 0
    refused = run_cli(*ingest_args(inputs))
    assert refused.returncode != 0 and "already exists" in refused.stderr
    assert run_cli(*ingest_args(inputs), "--force").returncode == 0


def test_cli_needs_an_explicit_output_path(inputs):
    args = [a for a in ingest_args(inputs) if a not in ("--out", str(inputs["out"]))]
    result = run_cli(*args)
    assert result.returncode == 2 and "--out" in result.stderr


def test_cli_names_a_missing_store_instead_of_failing_with_a_traceback(tmp_path):
    result = run_cli("kb_policy", db=tmp_path / "typo.rl")
    assert result.returncode != 0
    assert "typo.rl" in result.stderr and "Traceback" not in result.stderr


def test_a_chain_exactly_as_long_as_the_search_follows_is_accepted_and_fully_reached(inputs):
    steps = queries.MAX_HOPS
    inputs["config"].write_text(json.dumps(chain_config(steps)), encoding="utf-8")
    inputs["traces"].write_text(jsonl([{"id": "x", "outcome": "resolved", "used": ["k0"]}]), encoding="utf-8")
    ingest.build(inputs["out"], inputs["config"], inputs["traces"])
    reached = queries.impact(str(inputs["out"]), f"k{steps}")["riskiest"]
    assert [v["conversation"] for v in reached] == ["x"]


def test_the_output_file_name_must_end_in_rl(inputs):
    inputs["out"] = inputs["out"].with_suffix(".db")
    assert ".rl" in build_expecting_error(inputs)


def test_an_output_path_that_cannot_be_created_is_a_clear_error(inputs, tmp_path):
    (tmp_path / "blocker").write_text("a file, not a folder", encoding="utf-8")
    inputs["out"] = tmp_path / "blocker" / "mine.rl"
    assert "mine.rl" in build_expecting_error(inputs)


def test_cli_reports_an_output_path_that_cannot_be_created_without_a_traceback(inputs, tmp_path):
    (tmp_path / "blocker").write_text("a file, not a folder", encoding="utf-8")
    inputs["out"] = tmp_path / "blocker" / "mine.rl"
    result = run_cli(*ingest_args(inputs))
    assert result.returncode != 0 and "mine.rl" in result.stderr and "Traceback" not in result.stderr


def test_api_refuses_to_start_on_a_named_store_that_does_not_exist(tmp_path, monkeypatch):
    from oops_radar import api

    missing = str(tmp_path / "typo.rl")
    monkeypatch.setattr(api, "DB_PATH", missing)
    monkeypatch.setenv("OOPS_RADAR_DB", missing)
    with pytest.raises(RuntimeError, match="typo.rl"):
        with TestClient(api.app):
            pass
    assert not Path(missing).exists(), "sample data must not be built in place of the store that was asked for"
