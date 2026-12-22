"""Checks a list of company job boards and adds the live ones to your watchlist.

    cd backend
    python scripts/add_watchlist.py --table <PipelineTableName>            # check only, changes nothing
    python scripts/add_watchlist.py --table <PipelineTableName> --yes      # check, then add the live ones

Reads seed/watchlist.json (name, ats, boardToken, size). Each board is fetched from its public
Greenhouse, Lever or Ashby API from this computer. A board that answers is added; one that is gone or
has the wrong token is retried on the other systems; whatever is still missing is listed and skipped.
Boards found under another system or token are added only with --accept-moved. Companies already on your watchlist are left as they are.
Your other preferences, including your location filter, are not touched. The check counts roles in New York and in
the DC area (DC, Northern Virginia, Maryland) so you can see where each company hires. Add --only-near to skip boards
with no roles in either place right now; by default every live board is added, since roles open and close.
Uses your normal AWS credentials and region. Find the table name with:  aws dynamodb list-tables
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models import MAX_WATCHLIST, Preferences, WatchCompany  # noqa: E402
from jobs import ats  # noqa: E402

NEW_YORK = re.compile(r"new york|\bnyc\b|\bny\b|brooklyn|manhattan", re.I)
# DC, Northern Virginia and Maryland: "Washington, DC", "Arlington, VA", "Bethesda, MD", "DMV". A bare "Washington" is
# left out because it is usually the state, and "Arlington" alone could be Texas.
DMV = re.compile(
    r"\bd\.?c\.?\b|\bdmv\b|washington,?\s*(d\.?c|district)|\b(va|md)\b|virginia|maryland|reston|mclean|tysons|"
    r"bethesda|rockville|baltimore|herndon|fairfax|silver spring|alexandria",
    re.I,
)


RETRY_WAITS = (2, 6, 15)  # seconds to wait before each retry of a board that could not be reached
SYSTEMS = ("greenhouse", "lever", "ashby")


def _elsewhere(entry: dict, get) -> tuple[dict, list] | None:
    """The listed board does not exist. Try the same name on the other systems: companies move, and tokens differ."""
    slugs: list[str] = []
    for slug in (entry["boardToken"], re.sub(r"[^a-z0-9]", "", entry["name"].lower())):
        if slug and slug not in slugs:
            slugs.append(slug)
    for system in SYSTEMS:
        for slug in slugs:
            if (system, slug) == (entry["ats"], entry["boardToken"]):
                continue
            try:
                jobs = ats.fetch_company(entry["name"], system, slug, get)
            except Exception:
                continue
            if jobs:  # an empty board is not enough to say it is the same company
                return {**entry, "ats": system, "boardToken": slug}, jobs
    return None


def check(entry: dict, get=ats.http_get, sleep=time.sleep) -> dict:
    """Fetch one board. Returns the entry with 'ok', 'jobs', 'nyc', 'dmv' and, when it failed, 'error'.

    A board the site says does not exist ("not found") is final. Anything else (a timeout, a DNS failure, a rate
    limit, a server error) is a problem reaching the board, not proof it is gone, so it is retried and, if it keeps
    failing, marked 'unreachable' instead of 'not found'.

    A board that does not exist is then tried on the other two systems. If it turns up there the result carries
    'moved_from' and a 'sample' of its roles; such finds are only added with --accept-moved, because the same name
    can belong to another company.
    """
    result = {**entry, "ok": False, "jobs": 0, "nyc": 0, "dmv": 0, "error": "", "unreachable": False, "moved_from": "", "sample": ""}
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            jobs = ats.fetch_company(entry["name"], entry["ats"], entry["boardToken"], get)
        except ats.BoardError as error:
            result["error"] = str(error)
            if "not found" in result["error"] or "token" in result["error"]:
                if "not found" in result["error"]:
                    found = _elsewhere(entry, get)
                    if found:
                        guess, jobs = found
                        result.update(
                            ats=guess["ats"], boardToken=guess["boardToken"], ok=True, error="", jobs=len(jobs),
                            moved_from=f"{entry['ats']}:{entry['boardToken']}", sample="; ".join(j.title for j in jobs[:2]),
                            nyc=sum(1 for j in jobs if NEW_YORK.search(j.location or "")),
                            dmv=sum(1 for j in jobs if DMV.search(j.location or "")),
                        )
                return result  # a real answer: wrong token, or no such board
        except Exception as error:  # a board that returns something odd should not stop the rest
            result["error"] = f"unexpected response ({type(error).__name__})"
        else:
            result.update(
                ok=True,
                error="",
                jobs=len(jobs),
                nyc=sum(1 for j in jobs if NEW_YORK.search(j.location or "")),
                dmv=sum(1 for j in jobs if DMV.search(j.location or "")),
            )
            return result
        if attempt < len(RETRY_WAITS):
            sleep(RETRY_WAITS[attempt])
    result["unreachable"] = True
    return result


def merge(existing: list[WatchCompany], found: list[dict], limit: int = MAX_WATCHLIST) -> tuple[list[WatchCompany], list[str]]:
    """Existing entries first and unchanged, then each new live board. Returns the list and what was skipped for room."""
    have = {(c.ats, c.boardToken.lower()) for c in existing}
    names = {c.name.strip().lower() for c in existing}
    merged = list(existing)
    skipped: list[str] = []
    for item in found:
        key = (item["ats"], item["boardToken"].lower())
        if key in have or item["name"].strip().lower() in names:
            continue
        if len(merged) >= limit:
            skipped.append(item["name"])
            continue
        merged.append(WatchCompany(name=item["name"], ats=item["ats"], boardToken=item["boardToken"]))
        have.add(key)
        names.add(item["name"].strip().lower())
    return merged, skipped


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--profile", default="me", help="profile id to update (default: me)")
    parser.add_argument("--file", default=str(Path(__file__).resolve().parent.parent / "seed" / "watchlist.json"))
    parser.add_argument("--yes", action="store_true", help="write the live boards to your watchlist (default is a check only)")
    parser.add_argument("--only-near", action="store_true", help="skip boards with no New York or DC-area roles right now")
    parser.add_argument("--accept-moved", action="store_true",
                        help="also add boards found on another system or under another token (check the sample roles first)")
    parser.add_argument("--workers", type=int, default=4, help="boards read at once (default 4; lower it on a weak connection)")
    args = parser.parse_args()

    os.environ["PIPELINE_TABLE"] = args.table
    from app import store  # noqa: E402 (needs the table name set first)

    try:  # read your watchlist first, so a connection problem shows up now and not after the slow part
        prefs = store.get_preferences(args.profile)
    except Exception as error:
        sys.exit(f"Could not read your preferences from AWS ({type(error).__name__}). Check your internet connection, "
                 "VPN and AWS credentials, then run this again. Nothing was changed.")

    entries = json.loads(Path(args.file).read_text())
    print(f"Checking {len(entries)} boards (a board that cannot be reached is retried up to {len(RETRY_WAITS)} times)...")
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(check, entries))

    live = [r for r in results if r["ok"] and not r["moved_from"]]
    moved = [r for r in results if r["ok"] and r["moved_from"]]
    gone = [r for r in results if not r["ok"] and not r["unreachable"]]
    unreachable = [r for r in results if r["unreachable"]]
    quiet = [r for r in live if r["nyc"] == 0 and r["dmv"] == 0]
    keep = [r for r in live + (moved if args.accept_moved else []) if not args.only_near or r["nyc"] or r["dmv"]]

    print(f"\n{len(live)} boards answered, {len(moved)} were found somewhere else, {len(gone)} were not found on "
          f"Greenhouse, Lever or Ashby, {len(unreachable)} could not be reached.")
    if moved:
        print("\nFound on another system or under another token (check the sample roles are the right company):")
        for r in moved:
            print(f"  {r['name']:<26} was {r['moved_from']:<30} now {r['ats']}:{r['boardToken']:<20} {r['sample'][:60]}")
        print("  These will be added." if args.accept_moved else "  Not added yet. Run again with --accept-moved to include them.")
    if gone:
        print("\nNot found (a different token, or the company runs its own careers site):")
        for r in gone:
            print(f"  {r['name']:<28} {r['ats']}:{r['boardToken']:<24} {r['error']}")
        print("  Roles at companies with their own careers site still reach you through Adzuna and your LinkedIn alerts.")
    if unreachable:
        print("\nCould not be reached (your connection or the site, not necessarily a bad token). Run this again to retry:")
        for r in unreachable:
            print(f"  {r['name']:<28} {r['ats']}:{r['boardToken']:<24} {r['error']}")
        print("  Roles at companies with their own careers site still reach you through Adzuna and your LinkedIn alerts.")
        if len(unreachable) > max(5, len(results) // 10):
            print("\n  That is a lot. Your internet connection or DNS probably dropped during the run. "
                  "Run it again, or add --workers 2.")
    print(
        f"\nRoles right now: {sum(1 for r in live if r['nyc'])} boards have New York roles, "
        f"{sum(1 for r in live if r['dmv'])} have DC-area roles, {len(quiet)} have neither."
    )
    only_dmv = [r for r in live if r["dmv"] and not r["nyc"]]
    if only_dmv:
        print("  DC area only: " + ", ".join(r["name"] for r in only_dmv))
    if quiet:
        print("  Neither: " + ", ".join(r["name"] for r in quiet))
    by_size: dict[str, int] = {}
    for r in keep:
        by_size[r.get("size", "?")] = by_size.get(r.get("size", "?"), 0) + 1
    print("\nTo add: " + ", ".join(f"{n} {k}" for k, n in sorted(by_size.items())) + f" ({len(keep)} boards)")

    merged, skipped = merge(prefs.watchlist, keep)
    added = len(merged) - len(prefs.watchlist)
    print(f"{added} are new to your watchlist ({len(keep) - added - len(skipped)} were already on it).")
    if skipped:
        print(f"No room for {len(skipped)}: {', '.join(skipped)}")
    if not args.yes:
        print("\nNothing was changed. Run again with --yes to add them.")
        return
    prefs = Preferences(**{**prefs.model_dump(), "watchlist": [c.model_dump() for c in merged]})
    store.put_preferences(args.profile, prefs)
    print(f"Saved. Your watchlist now has {len(merged)} companies.")


if __name__ == "__main__":
    main()
