"""Moves the harvested boards with the most fitting roles onto your watchlist.

    cd backend
    python scripts/promote_harvested.py --table <PipelineTableName>            # look only, changes nothing
    python scripts/promote_harvested.py --table <PipelineTableName> --yes      # move them

A harvested board is already scanned every time. Moving one to the watchlist keeps it scanned, gives its roles the watchlist
bonus in the ranking, and lets you edit or remove it with the rest of your watchlist. This takes every active harvested board
that had MORE than 3 fitting roles when it was last checked (--above 3), best first, until the watchlist is full (1,000 companies).
Boards already on the watchlist are left alone, and each board moved is marked "watched" in the harvested list so it is not
scanned twice. The counts are from the last check, so run harvest_boards.py --recheck first if they are old.
Your other preferences are not touched. Uses your normal AWS credentials and region.
"""
import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models import MAX_WATCHLIST, DiscoveredCompany, Preferences, WatchCompany  # noqa: E402


@dataclass
class Plan:
    move: list[DiscoveredCompany]
    already: list[DiscoveredCompany]   # on the watchlist already; only their harvested entry needs marking
    left_out: list[DiscoveredCompany]  # qualified but there was no room


def make_plan(prefs: Preferences, discovered: list[DiscoveredCompany], above: int, limit: int = MAX_WATCHLIST) -> Plan:
    on_list = {f"{c.ats}:{c.boardToken}".lower() for c in prefs.watchlist if c.boardToken}
    chosen = [c for c in discovered if c.origin == "harvest" and c.status == "active" and c.hits > above]
    chosen.sort(key=lambda c: (-c.hits, c.name.lower()))
    plan = Plan([], [], [])
    room = max(limit - len(prefs.watchlist), 0)
    for company in chosen:
        if f"{company.ats}:{company.token}".lower() in on_list:
            plan.already.append(company)
        elif len(plan.move) < room:
            plan.move.append(company)
        else:
            plan.left_out.append(company)
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", "--pipeline-table", dest="table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--profile", default="me")
    parser.add_argument("--above", type=int, default=3, help="move boards with more than this many fitting roles (default 3)")
    parser.add_argument("--yes", action="store_true", help="make the change (without it nothing is changed)")
    args = parser.parse_args()

    os.environ["PIPELINE_TABLE"] = args.table
    from app import store  # noqa: E402 (needs the table name set first)

    prefs = store.get_preferences(args.profile)
    plan = make_plan(prefs, store.list_discovered(args.profile), args.above)
    print(f"Watchlist now: {len(prefs.watchlist):,} of {MAX_WATCHLIST:,} companies.")
    print(f"Harvested boards with more than {args.above} fitting roles: {len(plan.move) + len(plan.already) + len(plan.left_out):,} "
          f"({len(plan.move):,} to move, {len(plan.already):,} already on the watchlist, {len(plan.left_out):,} without room).")
    for company in plan.move[:40]:
        print(f"  {company.hits:>3}  {company.name[:34]:<34} {company.ats:<10} {company.sampleTitle[:50]}")
    if len(plan.move) > 40:
        print(f"  ... and {len(plan.move) - 40:,} more")
    if not args.yes:
        print("\nNothing was changed. Run again with --yes to move them.")
        return
    if plan.move:
        prefs.watchlist.extend(WatchCompany(name=c.name[:80], ats=c.ats, boardToken=c.token) for c in plan.move)
        store.put_preferences(args.profile, prefs)
    for company in plan.move + plan.already:
        store.set_discovered_status(args.profile, company.companyKey, "watched")
    print(f"\nMoved {len(plan.move):,} boards. Your watchlist now has {len(prefs.watchlist):,} companies.")


if __name__ == "__main__":
    main()
