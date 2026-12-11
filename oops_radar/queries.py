"""The questions Oops Radar asks the graph. All the real work is Cypher."""
from __future__ import annotations

from contextlib import contextmanager

import relate

MAX_HOPS = 3

# Every conversation that used the changed component, or something built on top of it.
# The path is returned too, so each hit can be explained: change -> ... -> conversation.
IMPACTED_CONVERSATIONS = f"""
MATCH p = (changed:Component {{id: $id}})<-[:DEPENDS_ON*0..{MAX_HOPS}]-(used:Component)<-[:USED]-(v:Conversation)
RETURN v.id AS conversation, v.topic AS topic, v.outcome AS outcome, v.text AS text,
       [n IN nodes(p) | n.id] AS path
"""

# Eval cases that test the changed component, or something built on top of it.
IMPACTED_EVALS = f"""
MATCH p = (changed:Component {{id: $id}})<-[:DEPENDS_ON*0..{MAX_HOPS}]-(tested:Component)<-[:EXERCISES]-(e:EvalCase)
RETURN e.id AS eval, e.name AS name, e.expected AS expected,
       [n IN nodes(p) | n.id] AS path
"""

# Eval cases built from a real chat that the change touches (a second, independent route).
EVALS_FROM_IMPACTED_CHATS = f"""
MATCH (changed:Component {{id: $id}})<-[:DEPENDS_ON*0..{MAX_HOPS}]-(used:Component)<-[:USED]-(v:Conversation)<-[:REPLAYS]-(e:EvalCase)
RETURN DISTINCT e.id AS eval, e.name AS name, v.id AS conversation
"""

RISK = {"escalated": 3, "complaint": 2, "resolved": 1}

# Write statements used by ingest.py. Every value goes in as a $parameter.
CREATE_COMPONENT = "CREATE (:Component {id: $id, kind: $kind, name: $name})"
LINK_DEPENDS_ON = "MATCH (a:Component {id: $a}), (b:Component {id: $b}) CREATE (a)-[:DEPENDS_ON]->(b)"
CREATE_CONVERSATION = "CREATE (:Conversation {id: $id, topic: $topic, outcome: $outcome, text: $text})"
LINK_USED = "MATCH (v:Conversation {id: $v}), (c:Component {id: $c}) CREATE (v)-[:USED]->(c)"
CREATE_EVAL = "CREATE (:EvalCase {id: $id, name: $name, expected: $expected})"
LINK_EXERCISES = "MATCH (e:EvalCase {id: $e}), (c:Component {id: $c}) CREATE (e)-[:EXERCISES]->(c)"
LINK_REPLAYS = "MATCH (e:EvalCase {id: $e}), (v:Conversation {id: $v}) CREATE (e)-[:REPLAYS]->(v)"


@contextmanager
def open_store(path: str, read_only: bool = True):
    conn = relate.connect(path, read_only=read_only)
    try:
        yield conn.cursor()
    finally:
        conn.close()


def list_components(path: str) -> list[dict]:
    with open_store(path) as cur:
        cur.execute("MATCH (c:Component) RETURN c.id AS id, c.kind AS kind, c.name AS name ORDER BY c.kind, c.id")
        return cur.fetchall()


def impact(path: str, component_id: str, top: int = 8) -> dict:
    """What would changing `component_id` put at risk?"""
    with open_store(path) as cur:
        cur.execute("MATCH (c:Component {id: $id}) RETURN c.name AS name, c.kind AS kind", {"id": component_id})
        found = cur.fetchall()
        if not found:
            raise KeyError(component_id)

        cur.execute(IMPACTED_CONVERSATIONS, {"id": component_id})
        chats = cur.fetchall()
        cur.execute(IMPACTED_EVALS, {"id": component_id})
        evals = cur.fetchall()
        cur.execute(EVALS_FROM_IMPACTED_CHATS, {"id": component_id})
        replay_evals = cur.fetchall()
        cur.execute("MATCH (v:Conversation) RETURN count(v) AS n")
        total = cur.fetchall()[0]["n"]

    # one chat can be reached by several paths; keep the shortest one
    best: dict[str, dict] = {}
    for row in chats:
        keep = best.get(row["conversation"])
        if keep is None or len(row["path"]) < len(keep["path"]):
            best[row["conversation"]] = row
    ranked = sorted(best.values(), key=lambda r: (-RISK[r["outcome"]], len(r["path"]), r["conversation"]))

    eval_map: dict[str, dict] = {}
    for row in evals:
        eval_map.setdefault(row["eval"], {**row, "why": "tests this component or something built on it"})
    for row in replay_evals:
        eval_map.setdefault(
            row["eval"],
            {"eval": row["eval"], "name": row["name"], "expected": None,
             "path": None, "why": f"was built from chat {row['conversation']}"},
        )

    outcomes = {"escalated": 0, "complaint": 0, "resolved": 0}
    for row in ranked:
        outcomes[row["outcome"]] += 1

    return {
        "component": {"id": component_id, **found[0]},
        "total_conversations": total,
        "affected_conversations": len(ranked),
        "affected_share": round(len(ranked) / total, 3) if total else 0.0,
        "outcomes": outcomes,
        "affected_evals": sorted(eval_map.values(), key=lambda r: r["eval"]),
        "riskiest": ranked[:top],
    }


def explain(path: str, component_id: str, conversation_id: str) -> list[str]:
    """Shortest chain from the changed component to one conversation: why is it affected?"""
    with open_store(path) as cur:
        cur.execute(IMPACTED_CONVERSATIONS, {"id": component_id})
        paths = [r["path"] for r in cur.fetchall() if r["conversation"] == conversation_id]
    if not paths:
        raise KeyError(conversation_id)
    return min(paths, key=len)
