"""Writes starter preferences (seed/preferences.json) into the pipeline table.

    cd backend
    python scripts/seed_preferences.py --table <PipelineTableName>

This REPLACES your saved preferences, so run it once on a fresh install. After that, edit them in
the web app. Find the table name with:  aws dynamodb list-tables  (look for JobCopilot-Data-Pipeline...)
Uses your normal AWS credentials and region.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store  # noqa: E402
from app.models import Preferences  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--profile", default="me", help="profile id to write (default: me)")
    parser.add_argument("--file", default=str(Path(__file__).resolve().parent.parent / "seed" / "preferences.json"))
    args = parser.parse_args()

    prefs = Preferences(**json.loads(Path(args.file).read_text()))
    os.environ["PIPELINE_TABLE"] = args.table
    store.put_preferences(args.profile, prefs)
    print(f"Saved preferences for '{args.profile}': {len(prefs.targetRoles)} roles, {len(prefs.watchlist)} companies.")


if __name__ == "__main__":
    main()
