"""Checks that the graph answers the questions Oops Radar is built for.

These test properties that must always hold, not exact numbers, so they stay valid
if the sample data is tweaked.
"""
import pytest
import relate
from fastapi.testclient import TestClient

from oops_radar import queries, seed


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("store") / "test.rl"
    seed.build(path)
    return str(path)


def test_store_is_a_real_file_that_survives_reopening(db):
    conn = relate.connect(db, read_only=True)
    cur = conn.cursor()
    cur.execute("MATCH (v:Conversation) RETURN count(v) AS n")
    assert cur.fetchall()[0]["n"] == seed.N_CONVERSATIONS
    conn.close()


def test_changing_the_system_level_prompt_touches_every_chat(db):
    r = queries.impact(db, "tone_prompt")
    assert r["affected_conversations"] == r["total_conversations"]


def test_narrow_change_touches_only_related_chats(db):
    r = queries.impact(db, "kb_returns")
    assert 0 < r["affected_conversations"] < r["total_conversations"]
    topics = {v["topic"] for v in queries.impact(db, "kb_returns", top=500)["riskiest"]}
    assert topics <= {"refund", "payment"}


def test_a_change_deep_in_the_graph_reaches_chats_through_other_components(db):
    # kb_returns is not used directly by any chat; it is reached through tools and prompts
    r = queries.impact(db, "kb_returns", top=500)
    assert all(len(v["path"]) >= 3 for v in r["riskiest"])


def test_every_explanation_path_runs_from_the_change_to_the_chat(db):
    r = queries.impact(db, "kb_returns", top=500)
    for v in r["riskiest"]:
        assert v["path"][0] == "kb_returns"
        assert v["path"][-1] == v["conversation"]


def test_riskiest_chats_come_first(db):
    r = queries.impact(db, "kb_returns", top=500)
    order = [queries.RISK[v["outcome"]] for v in r["riskiest"]]
    assert order == sorted(order, reverse=True)


def test_evals_to_rerun_include_the_ones_that_test_the_change(db):
    ids = {e["eval"] for e in queries.impact(db, "tool_cancel_order")["affected_evals"]}
    assert {"ev08", "ev09"} <= ids


def test_unknown_component_is_an_error(db):
    with pytest.raises(KeyError):
        queries.impact(db, "does_not_exist")


def test_explain_matches_impact_path(db):
    top = queries.impact(db, "kb_returns")["riskiest"][0]
    assert queries.explain(db, "kb_returns", top["conversation"])[0] == "kb_returns"


def test_every_chat_row_carries_what_the_phone_screen_shows(db):
    every_chat = queries.impact(db, "kb_returns")["affected_conversations"]
    rows = queries.impact(db, "kb_returns", top=every_chat)["riskiest"]
    assert len(rows) == every_chat > 0
    conn = relate.connect(db, read_only=True)
    try:
        cur = conn.cursor()
        cur.execute("MATCH (v:Conversation)-[:USED]->(c:Component) RETURN v.id AS chat, c.id AS used")
        used_by_chat: dict[str, set[str]] = {}
        for pair in cur.fetchall():
            used_by_chat.setdefault(pair["chat"], set()).add(pair["used"])
    finally:
        conn.close()
    for row in rows:
        assert {"conversation", "topic", "outcome", "text", "path"} <= set(row)
        assert row["outcome"] in queries.RISK
        assert row["path"][-1] == row["conversation"]
        # the step before the chat is a component that the chat used (the phone names it)
        assert row["path"][-2] in used_by_chat[row["conversation"]]


def test_http_api(db, monkeypatch):
    from oops_radar import api

    monkeypatch.setattr(api, "DB_PATH", db)
    with TestClient(api.app) as client:
        assert len(client.get("/api/components").json()) == len(seed.COMPONENTS)
        body = client.get("/api/impact/kb_returns").json()
        assert body["affected_conversations"] > 0
        assert client.get("/api/impact/nope").status_code == 404
        assert client.get("/").status_code == 200
