"""Deletes saved roles (and their outreach drafts) so the next scan starts clean.

    cd backend
    python scripts/clear_roles.py --postings-table <PostingsTableName> --pipeline-table <PipelineTableName>

It only LISTS what it would delete until you add --yes.

What goes:    roles that are new or dismissed, plus the outreach drafts for those roles.
What stays:   roles you tracked (they belong to an application), applications, company briefs, mail,
              the contacts cache, your preferences, the fact bank, discovered companies and usage counters.

Options:
    --before 2026-12-10     only roles first seen before this date (UTC), e.g. to clear the early test scans
    --keep-dismissed        leave dismissed roles alone, so they never come back as new
    --include-tracked       also delete tracked roles (their applications stay, but lose the posting link)
    --profile me            profile id (default: me)

Good to know: the scan skips any role it has already seen. After clearing, the next scan finds these roles again
and scores them again, which costs model dollars. Keep --keep-dismissed on if you do not want that for the ones you rejected.
Find the table names with:  aws dynamodb list-tables  (JobCopilot-Data-Pipeline..., JobCopilot-Data-Postings...)
Uses your normal AWS credentials and region.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store  # noqa: E402


def select(postings, before: str | None, keep_dismissed: bool, include_tracked: bool):
    out = []
    for p in postings:
        if p.status == "tracked" and not include_tracked:
            continue
        if p.status == "dismissed" and keep_dismissed:
            continue
        if before and p.firstSeenAt[:10] >= before:
            continue
        out.append(p)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--postings-table", required=True)
    parser.add_argument("--pipeline-table", required=True)
    parser.add_argument("--profile", default="me")
    parser.add_argument("--before", help="YYYY-MM-DD: only roles first seen before this day")
    parser.add_argument("--keep-dismissed", action="store_true")
    parser.add_argument("--include-tracked", action="store_true")
    parser.add_argument("--yes", action="store_true", help="actually delete (without it, nothing changes)")
    args = parser.parse_args()

    os.environ["POSTINGS_TABLE"] = args.postings_table
    os.environ["PIPELINE_TABLE"] = args.pipeline_table

    everything = store.list_postings(args.profile)
    doomed = select(everything, args.before, args.keep_dismissed, args.include_tracked)
    doomed_ids = {store.outreach_id(p.postingKey) for p in doomed}
    drafts = [r for r in store.list_outreach(args.profile) if r.outreachId in doomed_ids]

    kept = len(everything) - len(doomed)
    print(f"{len(everything)} roles saved: {len(doomed)} to delete, {kept} to keep.")
    print(f"{len(drafts)} outreach records go with them.")
    for p in doomed[:15]:
        print(f"  {p.firstSeenAt[:10]}  {p.status:9}  {p.score:3}  {p.company} - {p.title}")
    if len(doomed) > 15:
        print(f"  ... and {len(doomed) - 15} more")

    if not doomed:
        return
    if not args.yes:
        print("\nDry run: nothing deleted. Add --yes to delete.")
        return

    postings = store._postings_table()
    pipeline = store._pipeline_table()
    with postings.batch_writer() as batch:
        for p in doomed:
            batch.delete_item(Key={"profileId": args.profile, "postingKey": p.postingKey})
    with pipeline.batch_writer() as batch:
        for r in drafts:
            batch.delete_item(Key={"profileId": args.profile, "sk": store.OUTREACH_PREFIX + r.outreachId})
    print(f"\nDeleted {len(doomed)} roles and {len(drafts)} outreach records.")


if __name__ == "__main__":
    main()
