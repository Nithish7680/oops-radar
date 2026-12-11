"""Command line: python -m oops_radar kb_returns

Prints the same answer the web page shows, as plain text.
Set OOPS_RADAR_DB to read a store other than the sample one.

    python -m oops_radar ingest --config ... --traces ... --out ...

builds a store from your own files (see ingest.py).
"""
import os
import sys
from pathlib import Path

from . import ingest, queries

DEFAULT_DB = "data/oops_radar.rl"


def main() -> None:
    if sys.argv[1:2] == ["ingest"]:
        sys.exit(ingest.main(sys.argv[2:]))
    db = os.environ.get("OOPS_RADAR_DB", DEFAULT_DB)  # read at call time so tests and shells can change it
    if not Path(db).exists():
        sys.exit(f"No store at {db}. Build one with: python -m oops_radar ingest --help")
    if len(sys.argv) < 2:
        print("Pick something to change:")
        for c in queries.list_components(db):
            print(f"  {c['id']:<20} {c['name']}")
        print("\nThen run: python -m oops_radar <id>")
        return
    try:
        r = queries.impact(db, sys.argv[1], top=5)
    except KeyError:
        sys.exit(f"No component called {sys.argv[1]!r}. Run with no arguments to list them.")
    o = r["outcomes"]
    print(f"Changing {r['component']['name']} touches {r['affected_conversations']} of {r['total_conversations']} past chats")
    print(f"  {o['escalated']} handed off, {o['complaint']} complaints, {o['resolved']} resolved\n")
    print("Riskiest chats:")
    for v in r["riskiest"]:
        print(f"  {v['conversation']}  {v['outcome']:<9}  {' -> '.join(v['path'])}")
    print("\nRe-run these evals first:")
    for e in r["affected_evals"]:
        print(f"  {e['eval']}  {e['name']}")


if __name__ == "__main__":
    main()
