"""Loads starter facts (seed/facts.json, taken from the resume) into the fact bank.

    cd backend
    python scripts/seed_facts.py --table <FactsTableName>

Safe to run twice: a fact with the same type and title is skipped. After this, edit or add facts in
the web app. The Data stack prints the table name as the FactsTableName output.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store  # noqa: E402
from app.models import FactInput  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", required=True, help="name of the facts DynamoDB table")
    parser.add_argument("--profile", default="me", help="profile id to write (default: me)")
    parser.add_argument("--file", default=str(Path(__file__).resolve().parent.parent / "seed" / "facts.json"))
    args = parser.parse_args()

    os.environ["FACTS_TABLE"] = args.table
    facts = [FactInput(**item) for item in json.loads(Path(args.file).read_text(encoding="utf-8"))]
    existing = {(f.type, f.title) for f in store.list_facts(args.profile)}

    added = skipped = 0
    for fact in facts:
        if (fact.type, fact.title) in existing:
            skipped += 1
            continue
        store.create_fact(args.profile, fact)
        added += 1
    print(f"Facts for '{args.profile}': {added} added, {skipped} already there.")


if __name__ == "__main__":
    main()
