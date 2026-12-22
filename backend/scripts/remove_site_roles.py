"""Removes the saved roles whose posting link is on one website, such as builtin.com.

    cd backend
    python scripts/remove_site_roles.py --table <PipelineTableName>                        # look only (builtin.com)
    python scripts/remove_site_roles.py --table <PipelineTableName> --host builtin.com --yes

It only LISTS what it would delete until you add --yes. A role counts when its link is on the host you name or one of its
subdomains (www.builtin.com, for example). --host can be given more than once.

What goes:    those roles that are new or dismissed, with their outreach drafts.
What stays:   roles you tracked (they belong to an application) unless you add --include-tracked, and everything else.

Good to know: a role removed here is not remembered as seen. If a scan finds the same posting again it scores it again, which
costs model dollars; builtin.com is no longer searched, so that does not happen for it.
Uses your normal AWS credentials and region. Find the table names with:  aws dynamodb list-tables
"""
import argparse
import os
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def on_host(url: str, hosts: list[str]) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in (x.lower().strip(".") for x in hosts))


def select(postings, hosts: list[str], include_tracked: bool):
    return [p for p in postings if on_host(p.url, hosts) and (include_tracked or p.status != "tracked")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", "--pipeline-table", dest="table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--postings-table", help="name of the postings table (found automatically when left out)")
    parser.add_argument("--host", action="append", help="website to remove, e.g. builtin.com (default builtin.com)")
    parser.add_argument("--profile", default="me")
    parser.add_argument("--include-tracked", action="store_true", help="also delete roles you tracked (and their applications)")
    parser.add_argument("--yes", action="store_true", help="actually delete (without it, nothing changes)")
    args = parser.parse_args()
    hosts = args.host or ["builtin.com"]

    os.environ["PIPELINE_TABLE"] = args.table
    if args.postings_table:
        os.environ["POSTINGS_TABLE"] = args.postings_table
    elif not os.environ.get("POSTINGS_TABLE"):
        import boto3

        names: list[str] = []
        for page in boto3.client("dynamodb").get_paginator("list_tables").paginate():
            names += page["TableNames"]
        found = [n for n in names if n.startswith("JobCopilot-Data-Postings")]
        if len(found) != 1:
            sys.exit("Could not tell which table holds your postings. Run again with --postings-table <name>.")
        os.environ["POSTINGS_TABLE"] = found[0]
    from app import store  # noqa: E402 (needs the table names set first)

    everything = store.list_postings(args.profile)
    matching = [p for p in everything if on_host(p.url, hosts)]
    doomed = select(everything, hosts, args.include_tracked)
    by_status = Counter(p.status for p in matching)
    print(f"{len(everything)} roles saved; {len(matching)} are on {', '.join(hosts)} "
          f"({by_status['new']} new, {by_status['dismissed']} dismissed, {by_status['tracked']} tracked): "
          f"{len(doomed)} to delete, {len(matching) - len(doomed)} tracked ones kept.")
    for p in doomed[:15]:
        print(f"  {p.firstSeenAt[:10]}  {p.status:9}  {p.score:3}  {p.company} - {p.title}")
    if len(doomed) > 15:
        print(f"  ... and {len(doomed) - 15} more")
    if not doomed:
        return
    if not args.yes:
        print("\nDry run: nothing deleted. Add --yes to delete.")
        return
    for p in doomed:
        store.delete_posting(args.profile, p.postingKey)
    print(f"\nDeleted {len(doomed)} roles.")


if __name__ == "__main__":
    main()
