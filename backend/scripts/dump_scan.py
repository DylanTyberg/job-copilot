"""Dumps what a scan reads to one zip file you can send for analysis. Nothing is scored, saved or changed.

    cd backend
    python scripts/dump_scan.py --table <PipelineTableName>

It reads every company board you scan (watchlist plus active discovered) the way a scan does, then writes:

  roles.jsonl            every role that passes the location filter, with its full description and what each filter,
                         the phrase rules and the ranking say about it
  roles.csv              the same roles, one line each, to skim in a spreadsheet
  dropped_by_location.csv  every role the location filter dropped (no descriptions), with its location and title
  boards.csv             each board, how many roles it has, how many pass the location filter, and any read error
  saved_postings.jsonl   the roles already saved in the app (any source, including Adzuna and alerts) with scores
  summary.txt            your preferences and the counts

Descriptions for Greenhouse and SmartRecruiters take one request per role, so a full run takes a few minutes. Add
--no-descriptions for a quick run without them. No model is called, so it costs nothing.

Job-alert and Adzuna roles are not read here (Adzuna calls use up your monthly allowance); the ones already saved
appear in saved_postings.jsonl.
"""
import argparse
import csv
import json
import os
import re
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.models import Preferences  # noqa: E402
from jobs import ats, filtering, level, ranking  # noqa: E402

import entry_level_report as report  # noqa: E402

# Words that name no city: a location made only of these says nothing about where the office is.
_GENERIC = frozenset(
    "remote hybrid us usa u s united states america north anywhere multiple location locations various flexible "
    "onsite on site office based wfh work from home nationwide global worldwide or and the in".split()
)


def no_city(location: str) -> bool:
    """True when the location names no place, such as "Hybrid", "US" or "Remote - US"."""
    words = filtering._words(location).split()
    return bool(words) and all(word in _GENERIC for word in words)


def read_boards(boards: list[tuple[str, str, str, str]], fetch=ats.fetch_company, workers: int = 4):
    """(key, system, token, name) for each board. Returns every role and one (key, name, roles, error) line per board."""

    def one(board):
        key, system, token, name = board
        try:
            jobs = fetch(name, system, token)
        except Exception as error:  # noqa: BLE001 (a board that cannot be read is reported, not fatal)
            return key, name, [], str(error)[:200]
        for job in jobs:
            job.company_key = key
            job.company = job.company or name
        return key, name, jobs, ""

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, boards))
    return [job for _, _, jobs, _ in results for job in jobs], [(k, n, len(j), e) for k, n, j, e in results]


def read_description(job: ats.Job, get=ats.http_get) -> str:
    """Fills in the description when the board needs one more request. Returns an error text, or "" when it worked."""
    for attempt in range(2):
        try:
            ats.load_description(job, get)
            return ""
        except Exception as error:  # noqa: BLE001
            if attempt:
                return str(error)[:120]
    return ""


def describe_role(job: ats.Job, prefs: Preferences, seen: set[str], cached: dict, now: datetime, error: str = "") -> dict:
    """Everything the scan's free steps know about one role, as plain data."""
    text = job.description or ""
    age = filtering.age_days(job, now)
    reason = filtering.reject_reason(job, prefs, now)
    stage = reason or ("seen" if job.key in seen else "candidate")
    rule = level.rule_level(text) if text else None
    saved = cached.get(job.key)
    chosen = rule or (level.Level(saved["label"], saved.get("years"), saved.get("note") or "", saved.get("source") or "model") if saved else None)
    job.level, job.level_note = (chosen.label, chosen.note) if chosen else ("", "")
    welcome = level._OPEN.search(text)
    return {
        "key": job.key, "company": job.company, "company_key": job.company_key, "source": job.source, "ats": job.ats,
        "title": job.title, "location": job.location, "workplace": job.workplace, "posted_at": job.posted_at,
        "age_days": None if age is None else round(age, 1), "url": job.url, "salary": job.salary,
        "stage": stage,
        "title_ok": filtering.title_ok(job.title, prefs),
        "avoid_words": [w for w in prefs.avoidTitleWords if filtering.has_avoided_word(job.title, [w])],
        "age_ok": filtering.fresh_enough(job, prefs, now),
        "seen": job.key in seen,
        "software_title": report.is_software(job.title, prefs),
        "entry_title": report.looks_entry_level(job.title),
        "description_chars": len(text), "description_error": error,
        "years_mentioned": level.year_mentions(text), "required_years": filtering.required_years(text),
        "welcome_phrase": welcome.group(0) if welcome else "",
        "rule_level": rule.as_item() if rule else None,
        "cached_level": saved,
        "avoid_keyword": ranking.avoid_hit(job, prefs),
        "base_points": ranking.base_points(job, prefs, now).total,
        "full_points": ranking.full_points(job, prefs, now).total,
        "signals": ranking.full_points(job, prefs, now).notes,
        "description": text,
    }


def dropped_row(job: ats.Job, prefs: Preferences, now: datetime) -> dict:
    age = filtering.age_days(job, now)
    return {
        "company": job.company, "title": job.title, "location": job.location, "workplace": job.workplace, "ats": job.ats,
        "age_days": "" if age is None else round(age, 1), "no_city": no_city(job.location),
        "software_title": report.is_software(job.title, prefs), "entry_title": report.looks_entry_level(job.title), "url": job.url,
    }


ROLE_COLUMNS = ["stage", "company", "title", "location", "age_days", "software_title", "entry_title", "rule", "years",
                "base_points", "full_points", "url"]
DROPPED_COLUMNS = ["company", "title", "location", "workplace", "ats", "age_days", "no_city", "software_title", "entry_title", "url"]


def role_line(rec: dict) -> dict:
    rule = rec["rule_level"] or rec["cached_level"] or {}
    return {"stage": rec["stage"], "company": rec["company"], "title": rec["title"], "location": rec["location"],
            "age_days": "" if rec["age_days"] is None else rec["age_days"], "software_title": rec["software_title"],
            "entry_title": rec["entry_title"], "rule": rule.get("label", ""), "years": rule.get("years") or "",
            "base_points": rec["base_points"], "full_points": rec["full_points"], "url": rec["url"]}


def summary(prefs: Preferences, boards, roles, kept, dropped, saved_count: int) -> str:
    out = ["SCAN DUMP", "", "Preferences", json.dumps(prefs.model_dump(), indent=1, default=str)]
    failed = [b for b in boards if b[3]]
    out += ["", f"Boards: {len(boards)} read, {len(failed)} failed", *[f"  {k} ({n}): {e}" for k, n, _, e in failed[:40]]]
    out += ["", f"Roles read: {len(roles):,}. Passed the location filter: {len(kept):,}. Dropped by location: {len(dropped):,}."]
    stages = Counter(r["stage"] for r in kept)
    soft = Counter(r["stage"] for r in kept if r["software_title"])
    out += ["", "After the location filter (all roles | software-looking titles)"]
    out += [f"  {s:<10} {stages[s]:>6} | {soft[s]:>6}" for s in ("title", "avoid", "age", "seen", "candidate")]
    out += ["", f"Descriptions: {sum(1 for r in kept if r['description_chars'])} read, "
                f"{sum(1 for r in kept if r['description_error'])} failed, {sum(1 for r in kept if not r['description_chars'] and not r['description_error'])} empty"]
    labels = Counter((r["rule_level"] or {}).get("label", "unclear") for r in kept if r["software_title"] and r["description_chars"])
    out += ["", "Phrase and years rules on software-looking roles: " + ", ".join(f"{k} {v}" for k, v in sorted(labels.items()))]
    soft_dropped = [d for d in dropped if d["software_title"]]
    out += ["", f"Dropped by location: {sum(1 for d in dropped if d['no_city']):,} name no city; {len(soft_dropped):,} have software-looking titles "
                f"({sum(1 for d in soft_dropped if d['no_city']):,} of those name no city)."]
    out += ["Most common locations dropped (software-looking titles):"]
    out += [f"  {n:>5}  {loc or '(blank)'}" for loc, n in Counter(d["location"] for d in soft_dropped).most_common(40)]
    out += ["", f"Saved postings written: {saved_count}"]
    return "\n".join(out) + "\n"


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def write_files(folder: Path, prefs, boards, roles, kept, dropped, saved) -> Path:
    """Writes the files and returns the zip that holds them."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "roles.jsonl").open("w", encoding="utf-8") as handle:
        for rec in kept:
            handle.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    write_csv(folder / "roles.csv", ROLE_COLUMNS, [role_line(r) for r in kept])
    write_csv(folder / "dropped_by_location.csv", DROPPED_COLUMNS, dropped)
    on_board = Counter(r["company_key"] for r in kept)
    write_csv(folder / "boards.csv", ["board", "name", "roles", "pass_location", "error"],
              [{"board": k, "name": n, "roles": c, "pass_location": on_board[k], "error": e} for k, n, c, e in boards])
    with (folder / "saved_postings.jsonl").open("w", encoding="utf-8") as handle:
        for item in saved:
            handle.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
    (folder / "summary.txt").write_text(summary(prefs, boards, roles, kept, dropped, len(saved)), encoding="utf-8")
    archive = folder / f"{folder.name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in ("summary.txt", "roles.jsonl", "roles.csv", "dropped_by_location.csv", "boards.csv", "saved_postings.jsonl"):
            bundle.write(folder / name, name)
    return archive


def build(jobs: list[ats.Job], prefs: Preferences, seen: set[str], cached: dict, now: datetime, *, descriptions: bool = True,
          get=ats.http_get, workers: int = 8, progress=lambda done, total: None):
    """Splits roles by the location filter and describes the ones that pass. Returns (kept records, dropped rows)."""
    passed = [j for j in jobs if filtering.location_ok(j, prefs)]
    left = [dropped_row(j, prefs, now) for j in jobs if not filtering.location_ok(j, prefs)]
    errors: dict[str, str] = {}
    if descriptions:
        need = [j for j in passed if not j.description and j.detail_url]
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for job, error in zip(need, pool.map(lambda j: read_description(j, get), need)):
                if error:
                    errors[job.key] = error
                done += 1
                if done % 200 == 0:
                    progress(done, len(need))
    return [describe_role(j, prefs, seen, cached, now, errors.get(j.key, "")) for j in passed], left


def saved_postings(profile_id: str, store) -> list[dict]:
    return [p.model_dump() for p in store.list_postings(profile_id)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", "--pipeline-table", dest="table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--postings-table", help="name of the postings table (found automatically when left out)")
    parser.add_argument("--profile", default="me")
    parser.add_argument("--out", default=".", help="folder to write scan-dump-<date>/ into (default: here)")
    parser.add_argument("--no-descriptions", action="store_true", help="skip the per-role description requests (much faster)")
    parser.add_argument("--workers", type=int, default=8, help="parallel description requests (default 8)")
    args = parser.parse_args()

    os.environ["PIPELINE_TABLE"] = args.table
    if args.postings_table:
        os.environ["POSTINGS_TABLE"] = args.postings_table
    elif not os.environ.get("POSTINGS_TABLE"):
        import boto3

        names: list[str] = []
        for page in boto3.client("dynamodb").get_paginator("list_tables").paginate():
            names += page["TableNames"]
        postings = report.find_postings_table(names)
        if not postings:
            sys.exit("Could not tell which table holds your postings. Run again with --postings-table <name> "
                     "(aws dynamodb list-tables shows JobCopilot-Data-Postings...).")
        os.environ["POSTINGS_TABLE"] = postings
    from app import store  # noqa: E402 (needs the table name set first)

    now = datetime.now(timezone.utc)
    prefs = store.get_preferences(args.profile)
    seen = store.seen_posting_keys(args.profile)
    try:
        cached = store.get_levels(args.profile)
    except AttributeError:  # your code does not have the entry-level check yet
        cached = {}
    boards = [(f"{c.ats}:{c.boardToken}", c.ats, c.boardToken, c.name) for c in prefs.watchlist if c.ats != "other" and c.boardToken]
    have = {b[0] for b in boards}
    boards += [(k, c.ats, c.token, c.name) for k, c in ((c.companyKey, c) for c in store.list_discovered(args.profile))
               if c.status == "active" and k not in have]
    print(f"Reading {len(boards)} boards...")
    jobs, board_lines = read_boards(boards)
    for job in jobs:
        job.source = "watchlist" if job.company_key in have else "discovered"
    print(f"{len(jobs):,} roles. Reading descriptions for the ones that pass the location filter...")
    kept, dropped = build(jobs, prefs, seen, cached, now, descriptions=not args.no_descriptions, workers=args.workers,
                          progress=lambda done, total: print(f"  {done:,} of {total:,} descriptions"))
    folder = Path(args.out) / f"scan-dump-{now.strftime('%Y%m%d-%H%M')}"
    archive = write_files(folder, prefs, board_lines, jobs, kept, dropped, saved_postings(args.profile, store))
    print(f"\n{len(kept):,} roles passed the location filter, {len(dropped):,} were dropped by it.")
    print(f"Wrote {archive} ({archive.stat().st_size / 1_000_000:.1f} MB). Send that one file.")


if __name__ == "__main__":
    main()
