"""Clears the "Found by search" list in Preferences, so discovery starts fresh.

    cd backend
    python scripts/clear_discovered.py --pipeline-table <PipelineTableName>

It only LISTS what it would delete until you add --yes.

What goes:    companies found by search that you have not decided on (status "active").
What stays:   companies you ignored (so they do not come back), companies you moved to your watchlist, your
              preferences and watchlist, saved roles and everything else.

Options:
    --include-ignored   also clear ignored companies. Discovery can then find them again and scan them.
    --include-watched   also clear the list entries of companies you moved to your watchlist. The watchlist itself
                        (Preferences) is not touched, so they are still scanned.
    --all               both of the above: the whole list
    --reset-cursor      also restart discovery's rotation through your search queries from the first one
    --profile me        profile id (default: me)

Good to know: discovery will find companies again over the next scans, each search costing a Tavily credit
(monthly cap 600). Roles already saved from these companies stay on the Jobs page. Companies cleared here are
scanned again only if discovery finds them again.
Find the table name with:  aws dynamodb list-tables  (JobCopilot-Data-Pipeline...)
Uses your normal AWS credentials and region.
"""
import argparse
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store  # noqa: E402


def select(companies, include_ignored: bool, include_watched: bool):
    wanted = {"active"}
    if include_ignored:
        wanted.add("ignored")
    if include_watched:
        wanted.add("watched")
    return [c for c in companies if c.status in wanted]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pipeline-table", required=True)
    parser.add_argument("--profile", default="me")
    parser.add_argument("--include-ignored", action="store_true")
    parser.add_argument("--include-watched", action="store_true")
    parser.add_argument("--all", action="store_true", help="same as --include-ignored --include-watched")
    parser.add_argument("--reset-cursor", action="store_true")
    parser.add_argument("--yes", action="store_true", help="actually delete (without it, nothing changes)")
    args = parser.parse_args()

    os.environ["PIPELINE_TABLE"] = args.pipeline_table

    everything = store.list_discovered(args.profile)
    doomed = select(everything, args.include_ignored or args.all, args.include_watched or args.all)
    by_status = Counter(c.status for c in everything)
    print(f"{len(everything)} companies in the list ({by_status['active']} active, {by_status['watched']} watched, "
          f"{by_status['ignored']} ignored): {len(doomed)} to delete, {len(everything) - len(doomed)} to keep.")
    for c in doomed[:15]:
        print(f"  {c.status:8}  {c.ats:15} {c.name}")
    if len(doomed) > 15:
        print(f"  ... and {len(doomed) - 15} more")

    if not doomed and not args.reset_cursor:
        return
    if not args.yes:
        print("\nDry run: nothing deleted. Add --yes to delete.")
        return

    pipeline = store._pipeline_table()
    with pipeline.batch_writer() as batch:
        for c in doomed:
            batch.delete_item(Key={"profileId": args.profile, "sk": store.DISCOVERED_PREFIX + c.companyKey})
    print(f"\nDeleted {len(doomed)} companies from the list.")
    if args.reset_cursor:
        pipeline.delete_item(Key={"profileId": args.profile, "sk": store.CURSOR_SORT_KEY})
        print("Discovery will start again from its first search query.")


if __name__ == "__main__":
    main()
