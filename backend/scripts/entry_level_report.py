"""Shows where entry-level roles are lost on the way to scoring.

    cd backend
    python scripts/entry_level_report.py --table <PipelineTableName>

The postings table is found by name (JobCopilot-Data-Postings...); add --postings-table <name> if that fails.

Reads your saved preferences, reads every company board you scan (watchlist plus active discovered), and follows the
roles that look entry-level (junior, new grad, early career, associate, "Engineer I" and similar) through the same steps
a scan uses: location, title, avoid words, age, already scored, then ranking and the scoring queue. It prints how many are
lost at each step, which age limit would let them through, and whether the ones that were scored got fair scores.
Nothing is written or changed. Job-alert and Adzuna roles are not included, because they are not on a board.
"""
import argparse
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models import Preferences  # noqa: E402
from jobs import ats, filtering, ranking  # noqa: E402

ENTRY = re.compile(
    r"\b(junior|jr|entry[\s-]*level|new[\s-]*grad(?:uate)?s?|graduate|early[\s-]*(?:career|talent)|associate|university|"
    r"campus|apprentice|rotational)\b|\b(?:engineer|developer|swe|sde|programmer)\s*(?:i|1)\b|\blevel\s*1\b",
    re.I,
)
SENIOR = re.compile(r"\b(senior|sr|staff|principal|lead|manager|director|head|vp)\b", re.I)
AGE_STEPS = (7, 14, 30, 60, 120, 180, 365)


def per_company(prefs, scout) -> int:
    """Roles per company a scan scores: the preference when your code has it, else the older fixed cap."""
    return getattr(prefs, "perCompany", None) or getattr(scout, "MAX_PER_COMPANY", 1)


def board_share(prefs) -> int:
    return getattr(prefs, "boardShare", 100)  # older code had no Adzuna or alert roles competing, so boards had every slot


def alert_share(prefs) -> int:
    return getattr(prefs, "alertShare", 0)


def pick(ranked, limit: int, per: int, share: int, alerts: int = 0):
    """The queue the way your code builds it: with the source shares when it has them, otherwise the plain per-company spread."""
    if hasattr(ranking, "split_quota"):
        try:
            return ranking.split_quota(ranked, limit, per, share, alerts)
        except TypeError:  # an older split_quota takes only the board share
            return ranking.split_quota(ranked, limit, per, share)
    return ranking.spread(ranked, limit, per)


def looks_entry_level(title: str) -> bool:
    return bool(ENTRY.search(title or "")) and not SENIOR.search(title or "")


def is_software(title: str, prefs: Preferences) -> bool:
    return filtering.engineering_title(title) or filtering.title_matches(title, prefs.targetRoles)


def classify(job: ats.Job, prefs: Preferences, seen: set[str], now: datetime) -> str:
    """Where a role stops: location, title, avoid, age, seen, or candidate (it gets through the free filters)."""
    reason = filtering.reject_reason(job, prefs, now)
    if reason:
        return reason
    return "seen" if job.key in seen else "candidate"


def age_table(jobs: list[ats.Job], prefs: Preferences, now: datetime) -> dict[int, int]:
    """Of the roles that pass every filter except age, how many each age limit would keep. Undated roles always pass."""
    ages = []
    for job in jobs:
        if filtering.location_ok(job, prefs) and filtering.title_ok(job.title, prefs) and not filtering.has_avoided_word(job.title, prefs.avoidTitleWords):
            ages.append(filtering.age_days(job, now))
    return {limit: sum(1 for a in ages if a is None or a <= limit) for limit in AGE_STEPS}


def fetch_all(boards: list[tuple[str, str, str, str]]) -> tuple[list[ats.Job], int]:
    """(company key, ats, token, name) for each board. Returns every role found and how many boards could not be read."""
    def one(board):
        key, system, token, name = board
        try:
            jobs = ats.fetch_company(name, system, token)
        except Exception:
            return None
        for job in jobs:
            job.company_key = key
            job.company = job.company or name
        return jobs

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, boards))
    return [job for jobs in results if jobs for job in jobs], sum(1 for r in results if r is None)


def describe(job: ats.Job, now: datetime) -> str:
    age = filtering.age_days(job, now)
    return f"{job.company[:22]:<22} {job.title[:56]:<56} {job.location[:26]:<26} {'' if age is None else f'{age:.0f}d'}"


def find_postings_table(names: list[str]) -> str | None:
    """The one table whose name starts with JobCopilot-Data-Postings, or None when there is not exactly one."""
    found = [n for n in names if n.startswith("JobCopilot-Data-Postings")]
    return found[0] if len(found) == 1 else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", "--pipeline-table", dest="table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--postings-table", help="name of the postings table (found automatically when left out)")
    parser.add_argument("--profile", default="me")
    parser.add_argument("--examples", type=int, default=6, help="example roles to list for each step (default 6)")
    args = parser.parse_args()

    os.environ["PIPELINE_TABLE"] = args.table
    if args.postings_table:
        os.environ["POSTINGS_TABLE"] = args.postings_table
    elif not os.environ.get("POSTINGS_TABLE"):
        import boto3

        names: list[str] = []
        for page in boto3.client("dynamodb").get_paginator("list_tables").paginate():
            names += page["TableNames"]
        postings = find_postings_table(names)
        if not postings:
            sys.exit("Could not tell which table holds your postings. Run again with --postings-table <name> "
                     "(aws dynamodb list-tables shows JobCopilot-Data-Postings...).")
        os.environ["POSTINGS_TABLE"] = postings
    from app import store  # noqa: E402 (needs the table name set first)
    from jobs import scout  # noqa: E402

    now = datetime.now(timezone.utc)
    prefs = store.get_preferences(args.profile)
    seen = store.seen_posting_keys(args.profile)
    boards = [(f"{c.ats}:{c.boardToken}", c.ats, c.boardToken, c.name) for c in prefs.watchlist if c.ats != "other" and c.boardToken]
    have = {b[0] for b in boards}
    boards += [(k, c.ats, c.token, c.name) for k, c in ((c.companyKey, c) for c in store.list_discovered(args.profile))
               if c.status == "active" and k not in have]
    print(f"Reading {len(boards)} boards...")
    jobs, failed = fetch_all(boards)
    for job in jobs:
        job.source = "watchlist" if job.company_key in have else "discovered"
    software = [j for j in jobs if is_software(j.title, prefs)]
    entry = [j for j in software if looks_entry_level(j.title)]
    print(f"{len(jobs):,} roles on {len(boards) - failed} boards ({failed} could not be read). "
          f"{len(software):,} look like software work; {len(entry):,} of those look entry-level "
          f"({100 * len(entry) // max(len(software), 1)}%).")
    print(f"Your filters: age limit {prefs.maxPostingAgeDays or 'none'} days, years limit {prefs.maxYearsExperience or 'none'}, "
          f"broad titles {'on' if prefs.broadTitles else 'off'}, {per_company(prefs, scout)} role(s) per company.\n")

    # 1. Where the entry-level roles stop.
    steps = Counter(classify(j, prefs, seen, now) for j in entry)
    mid = Counter(classify(j, prefs, seen, now) for j in software if j not in entry)
    labels = {"location": "wrong place", "title": "title does not match your target roles", "avoid": "an avoid word in the title",
              "age": "older than your age limit", "seen": "already scored in an earlier scan", "candidate": "got through the free filters"}
    print("Step 1: free filters (entry-level roles | all other software roles)")
    for key in ("location", "title", "avoid", "age", "seen", "candidate"):
        print(f"  {labels[key]:<44} {steps[key]:>5} | {mid[key]:>5}")
    for key in ("location", "title", "avoid", "age"):
        shown = [j for j in entry if classify(j, prefs, seen, now) == key][: args.examples]
        if shown:
            print(f"\n  Examples lost to {key}:")
            for j in shown:
                print("    " + describe(j, now))

    # 2. What a different age limit would do.
    table = age_table(entry, prefs, now)
    print("\nStep 2: entry-level roles that would pass every filter at each age limit")
    print("  " + "   ".join(f"{limit}d: {count}" for limit, count in table.items()))

    # 3. Ranking and the scoring queue, the way a scan builds it (boards only).
    candidates = [j for j in software if classify(j, prefs, seen, now) == "candidate"]
    ranked = ranking.by_points([(j, ranking.base_points(j, prefs, now)) for j in candidates], now)
    pool = pick(ranked, scout.MAX_SCORED_PER_RUN * scout.POOL_MULTIPLIER, per_company(prefs, scout) * scout.POOL_MULTIPLIER, board_share(prefs), alert_share(prefs))
    in_pool = {id(j) for j, _ in pool}
    print(f"\nStep 3: ranking. {len(candidates):,} candidates; the best {len(pool)} get their descriptions read.")
    print(f"  Entry-level among the candidates: {sum(1 for j in candidates if looks_entry_level(j.title))}; in the pool: "
          f"{sum(1 for j, _ in pool if looks_entry_level(j.title))}")

    def read(item):
        job, _ = item
        try:
            ats.load_description(job)
        except Exception:
            return job, False
        return job, True

    with ThreadPoolExecutor(max_workers=8) as workers:
        loaded = list(workers.map(read, pool))
    survivors, skipped = [], []
    for job, ok in loaded:
        if not ok:
            continue
        hit = ranking.avoid_hit(job, prefs)
        needed = filtering.required_years(job.description) if prefs.maxYearsExperience is not None else 0
        if hit or (prefs.maxYearsExperience is not None and needed > prefs.maxYearsExperience):
            skipped.append((job, f'mentions "{hit}"' if hit else f"asks for {needed}+ years"))
        else:
            survivors.append((job, ranking.full_points(job, prefs, now)))
    queue = pick(ranking.by_points(survivors, now), scout.MAX_SCORED_PER_RUN, per_company(prefs, scout), board_share(prefs), alert_share(prefs))
    entry_skipped = [(j, why) for j, why in skipped if looks_entry_level(j.title)]
    print(f"  After reading: {len(skipped)} skipped for avoid words or years ({len(entry_skipped)} entry-level).")
    for j, why in entry_skipped[: args.examples]:
        print(f"    {describe(j, now)}  [{why}]")
    queued = {id(j) for j, _ in queue}
    print(f"\nStep 4: the scoring queue ({len(queue)} roles). Entry-level in it: {sum(1 for j, _ in queue if looks_entry_level(j.title))}")
    for j, pts in queue:
        print(f"  {pts.total:>4}  {'*' if looks_entry_level(j.title) else ' '} {describe(j, now)}")
    print("  (* = looks entry-level)")
    left_out = [(j, p) for j, p in survivors if looks_entry_level(j.title) and id(j) not in queued]
    if left_out:
        print(f"\n  Entry-level roles that were read but not queued ({len(left_out)}):")
        for j, p in sorted(left_out, key=lambda it: -it[1].total)[: args.examples]:
            print(f"    {p.total:>4}  {describe(j, now)}")
    if in_pool and not any(id(j) in in_pool for j in entry if j in candidates):
        print("\n  None of the entry-level candidates made the pool: the ranking is the problem, not the filters.")

    # 4. Did the model treat the entry-level roles it did score fairly?
    scored = [p for p in store.list_postings(args.profile) if p.score is not None]
    low = [p.score for p in scored if looks_entry_level(p.title)]
    other = [p.score for p in scored if not looks_entry_level(p.title)]
    print(f"\nStep 5: scores you already have. {len(scored)} scored roles.")
    if low and other:
        print(f"  entry-level-looking: {len(low)} roles, average {sum(low) / len(low):.0f}; others: {len(other)} roles, average {sum(other) / len(other):.0f}")
    else:
        print(f"  entry-level-looking: {len(low)}; others: {len(other)}. Not enough of both to compare.")


if __name__ == "__main__":
    main()
