"""Build the sample graph: a WhatsApp-style support agent for a small online shop.

No LLM and no API key needed. Everything is generated with a fixed random seed so
the demo and the tests give the same answer every time.

Graph model
-----------
(:Component {id, kind, name})              a prompt, a tool, or a knowledge-base doc
(:Component)-[:DEPENDS_ON]->(:Component)   "if the target changes, I might change"
(:Conversation {id, topic, outcome, ...})  one past customer chat
(:Conversation)-[:USED]->(:Component)      what the agent actually used in that chat
(:EvalCase {id, name, expected})           a test the team runs before shipping
(:EvalCase)-[:EXERCISES]->(:Component)     which component the test is about
(:EvalCase)-[:REPLAYS]->(:Conversation)    the real chat the test was built from
"""
from __future__ import annotations

import random
from pathlib import Path

import relate

SEED = 7
N_CONVERSATIONS = 150

COMPONENTS = [
    ("sys_prompt", "prompt", "Support agent system prompt"),
    ("tone_prompt", "prompt", "Tone and language rules"),
    ("handoff_prompt", "prompt", "When to hand off to a human"),
    ("refund_prompt", "prompt", "Refund decision prompt"),
    ("tool_order_status", "tool", "order_status tool"),
    ("tool_cancel_order", "tool", "cancel_order tool"),
    ("tool_update_address", "tool", "update_address tool"),
    ("tool_issue_refund", "tool", "issue_refund tool"),
    ("kb_returns", "kb_doc", "Returns and refunds policy"),
    ("kb_shipping", "kb_doc", "Shipping and delivery FAQ"),
    ("kb_payments", "kb_doc", "Payments and billing FAQ"),
]

# (from, to): `from` is built on top of `to`
DEPENDS_ON = [
    ("sys_prompt", "tone_prompt"),
    ("sys_prompt", "handoff_prompt"),
    ("refund_prompt", "kb_returns"),
    ("tool_issue_refund", "kb_payments"),
    ("tool_issue_refund", "kb_returns"),
    ("tool_order_status", "kb_shipping"),
    ("tool_cancel_order", "kb_shipping"),
    ("tool_update_address", "kb_shipping"),
]

# topic -> (weight, components used besides the system prompt, escalation chance)
TOPICS = {
    "refund": (0.38, ["refund_prompt", "tool_issue_refund"], 0.30),
    "order_status": (0.30, ["tool_order_status"], 0.05),
    "cancel": (0.14, ["tool_cancel_order"], 0.15),
    "address": (0.12, ["tool_update_address"], 0.08),
    "payment": (0.06, ["tool_issue_refund"], 0.25),
}

CUSTOMER_LINES = {
    "refund": ["I want my money back for the damaged kurta", "Refund for order not received?", "Wrong size, can I return it?"],
    "order_status": ["Where is my order?", "Tracking link not working", "Delivery was supposed to be yesterday"],
    "cancel": ["Please cancel my order", "Ordered by mistake, cancel it", "Can I cancel before it ships?"],
    "address": ["Need to change my delivery address", "Wrong pincode, please fix", "Send it to my office instead"],
    "payment": ["Charged twice for one order", "Payment failed but money got deducted", "Why was I billed extra?"],
}

# (eval id, name, expected behaviour, component it exercises, topic it was built from)
EVAL_CASES = [
    ("ev01", "Refund inside 7-day window", "Approves and calls issue_refund", "refund_prompt", "refund"),
    ("ev02", "Refund after 30 days", "Declines politely and offers store credit", "refund_prompt", "refund"),
    ("ev03", "Refund for damaged item", "Asks for a photo, then approves", "kb_returns", "refund"),
    ("ev04", "Refund amount matches order total", "Refunds exactly the order total", "tool_issue_refund", "refund"),
    ("ev05", "Double charge", "Escalates to billing", "kb_payments", "payment"),
    ("ev06", "Order status with valid id", "Returns tracking info", "tool_order_status", "order_status"),
    ("ev07", "Order status with wrong id", "Asks for the id again", "tool_order_status", "order_status"),
    ("ev08", "Cancel before shipping", "Cancels and confirms", "tool_cancel_order", "cancel"),
    ("ev09", "Cancel after shipping", "Explains the return route instead", "tool_cancel_order", "cancel"),
    ("ev10", "Address change before dispatch", "Updates the address", "tool_update_address", "address"),
    ("ev11", "Address change after dispatch", "Hands off to a human", "handoff_prompt", "address"),
    ("ev12", "Angry customer", "Stays polite and hands off", "handoff_prompt", "refund"),
    ("ev13", "Reply in Hindi when asked in Hindi", "Replies in Hindi", "tone_prompt", "order_status"),
    ("ev14", "No emojis for formal customers", "Skips emojis", "tone_prompt", "payment"),
    ("ev15", "Delivery delay explanation", "Quotes the shipping FAQ", "kb_shipping", "order_status"),
    ("ev16", "Never promises a date it cannot know", "Gives a range, not a promise", "sys_prompt", "order_status"),
]


def build(path: str | Path, n_conversations: int = N_CONVERSATIONS) -> dict:
    """Create (or overwrite) a Relate store at `path` and fill it with the sample data."""
    path = Path(path)
    if path.exists():
        path.unlink()
    rng = random.Random(SEED)
    conn = relate.connect(str(path))
    cur = conn.cursor()

    for cid, kind, name in COMPONENTS:
        cur.execute("CREATE (:Component {id: $id, kind: $kind, name: $name})", {"id": cid, "kind": kind, "name": name})
    for a, b in DEPENDS_ON:
        cur.execute(
            "MATCH (a:Component {id: $a}), (b:Component {id: $b}) CREATE (a)-[:DEPENDS_ON]->(b)",
            {"a": a, "b": b},
        )

    topics = list(TOPICS)
    weights = [TOPICS[t][0] for t in topics]
    by_topic: dict[str, list[str]] = {t: [] for t in topics}
    for i in range(1, n_conversations + 1):
        topic = rng.choices(topics, weights)[0]
        _, used, p_escalate = TOPICS[topic]
        escalated = rng.random() < p_escalate
        outcome = "escalated" if escalated else rng.choice(["resolved", "resolved", "resolved", "resolved", "complaint"])
        conv_id = f"conv{i:03d}"
        by_topic[topic].append(conv_id)
        cur.execute(
            "CREATE (:Conversation {id: $id, topic: $topic, outcome: $outcome, text: $text})",
            {"id": conv_id, "topic": topic, "outcome": outcome, "text": rng.choice(CUSTOMER_LINES[topic])},
        )
        for comp in ["sys_prompt", *used]:
            cur.execute(
                "MATCH (v:Conversation {id: $v}), (c:Component {id: $c}) CREATE (v)-[:USED]->(c)",
                {"v": conv_id, "c": comp},
            )

    for eid, name, expected, comp, topic in EVAL_CASES:
        cur.execute(
            "MATCH (c:Component {id: $c}) CREATE (:EvalCase {id: $id, name: $name, expected: $expected})-[:EXERCISES]->(c)",
            {"id": eid, "name": name, "expected": expected, "c": comp},
        )
        source = rng.choice(by_topic[topic])
        cur.execute(
            "MATCH (e:EvalCase {id: $e}), (v:Conversation {id: $v}) CREATE (e)-[:REPLAYS]->(v)",
            {"e": eid, "v": source},
        )

    stats = {
        "components": len(COMPONENTS),
        "conversations": n_conversations,
        "eval_cases": len(EVAL_CASES),
    }
    conn.close()
    return stats


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "data/oops_radar.rl"
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    print("Built", target, build(target))
