"""Finds job boards you have never heard of, keeps the ones with roles that fit you, and adds them to the scan.

    cd backend
    python scripts/harvest_boards.py --table <PipelineTableName>            # look only, changes nothing
    python scripts/harvest_boards.py --table <PipelineTableName> --yes      # then add the boards that have fitting roles

Greenhouse, Lever and Ashby have no public list of companies, but Common Crawl (a free public archive of web pages) has an
index of the pages it captured. This script asks that index for pages on boards.greenhouse.io, job-boards.greenhouse.io,
jobs.lever.co and jobs.ashbyhq.com and reads the company name out of each address. It then reads each company's public board,
the way a scan does, and keeps the boards with at least one role that passes your location filter, matches your target roles
(or looks like software work, with broad titles on) and has none of your skip-title words. Age is ignored, since a scan
treats age as a ranking signal. A kept board is saved like a company found by search, marked as harvested, and is read on every
scan. Companies already on your watchlist or already found are left alone.

The index is large, so by default it reads a spread of pages from the 2 newest crawls (--max-pages per site and crawl,
--crawls). It prints how much of the index that covered. A run can take a while and is polite on purpose; press Ctrl+C at any
time and the names found so far are saved to --slugs-file, so --skip-crawl can pick up from there. Boards change, so run it
again now and then with --recheck, which looks at the boards it added before and turns off the ones with no fitting role.

No list from the index is perfect: it is weeks or months old, so the newest startups are missing and some boards are gone.
--from-file adds names from any other source (one board address, or "greenhouse:acme", per line).

Uses your normal AWS credentials and region. Find the table name with:  aws dynamodb list-tables
"""
import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models import DiscoveredCompany, Preferences  # noqa: E402
from jobs import ats, discovery, filtering  # noqa: E402

CC_INDEX = "https://index.commoncrawl.org"
USER_AGENT = "job-copilot-harvest/1.0 (one person's job search; slow and polite)"
HOSTS = [host for hosts in discovery.BOARD_HOSTS.values() for host in hosts]
SYSTEMS = ("greenhouse", "lever", "ashby")
AUTO_OFF = "No fitting roles when last checked"
CC_RETRY_WAITS = (3, 10, 30, 60)  # seconds before each retry when the index says to slow down or is busy


# --------------------------------------------------------------- Common Crawl

CA_BUNDLE = ""  # a file of trusted certificates, from --ca-bundle; empty means certifi's list when installed, else the system's


def tls_context() -> ssl.SSLContext:
    """Certificates are always checked. certifi's list is used when it is installed, because a computer's own list can be out of date."""
    if CA_BUNDLE:
        return ssl.create_default_context(cafile=CA_BUNDLE)
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def is_certificate_error(error: BaseException) -> bool:
    return isinstance(error, ssl.SSLError) or isinstance(getattr(error, "reason", None), ssl.SSLError)


def explain_certificate_error(error: BaseException) -> str:
    reason = getattr(error, "reason", error)
    return (
        f"Could not verify the security certificate of index.commoncrawl.org ({str(reason)[:140]}).\n"
        "Nothing was changed, and the script will not skip the check. Most likely causes:\n"
        f"  1. This computer's clock is wrong. It says {datetime.now().strftime('%Y-%m-%d %H:%M')}.\n"
        "  2. The site's certificate, or one in its chain, has expired. Open https://index.commoncrawl.org/collinfo.json in your\n"
        "     browser and click the padlock to see the dates. If it has expired, wait for the site to fix it.\n"
        "  3. This computer's list of trusted certificates is out of date. Run  pip install --upgrade certifi  and try again\n"
        "     (the script uses certifi's list when it is installed), or pass --ca-bundle with a file of trusted certificates.\n"
        "  4. A work or school network that inspects traffic. Try another network.\n"
        "Meanwhile --from-file names.txt works without the index."
    )


def http_text(url: str, timeout: int = 90) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout, context=tls_context()) as response:
        return response.read().decode("utf-8", "replace")


def polite_get(url: str, get=http_text, sleep=time.sleep) -> str:
    """One request, retried when the index is busy (it answers 503 when asked too fast)."""
    for wait in (*CC_RETRY_WAITS, None):
        try:
            return get(url)
        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or wait is None:
                raise
        except (urllib.error.URLError, TimeoutError) as error:
            if wait is None or is_certificate_error(error):
                raise  # waiting does not fix a certificate
        sleep(wait)
    raise RuntimeError("unreachable")


def latest_crawls(count: int, get=polite_get) -> list[str]:
    data = json.loads(get(f"{CC_INDEX}/collinfo.json"))
    return [item["id"] for item in data[:count]]


PREFIXES = "abcdefghijklmnopqrstuvwxyz0123456789"  # the first character of a company name in a board address


def _query(crawl: str, host: str, prefix: str = "", **extra) -> str:
    params = {"url": f"{host}/{prefix}*", "output": "json", "fl": "url", "filter": "status:200", **extra}
    return f"{CC_INDEX}/{crawl}-index?{urlencode(params)}"


def no_captures(error: BaseException) -> bool:
    """The index answers 404 when it has no pages for the address asked about."""
    return isinstance(error, urllib.error.HTTPError) and error.code == 404


def count_pages(crawl: str, host: str, get=polite_get, prefix: str = "") -> int:
    try:
        text = get(_query(crawl, host, prefix, showNumPages="true")).strip()
    except urllib.error.HTTPError as error:
        if no_captures(error):
            return 0
        raise
    return int(json.loads(text.splitlines()[0])["pages"]) if text else 0


def choose_pages(total: int, limit: int) -> list[int]:
    """Every page, or `limit` pages spread evenly across the index (which is in alphabetical order of address)."""
    if total <= 0:
        return []
    if limit <= 0 or total <= limit:
        return list(range(total))
    if limit == 1:
        return [0]
    return sorted({round(i * (total - 1) / (limit - 1)) for i in range(limit)})


def board_urls(crawl: str, host: str, page: int, get=polite_get, prefix: str = "") -> list[str]:
    urls = []
    try:
        text = get(_query(crawl, host, prefix, page=page))
    except urllib.error.HTTPError as error:
        if no_captures(error):
            return []
        raise
    for line in text.splitlines():
        try:
            urls.append(json.loads(line)["url"])
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return urls


def valid_token(token: str) -> bool:
    return len(token) >= 2 and not token.isdigit()


def add_slug(found: dict, url: str) -> bool:
    """Records the (system, token) a board address names. Returns True when it is new."""
    pair = discovery.board_from_url(url)
    if not pair or pair[0] not in SYSTEMS or not valid_token(pair[1]):
        return False
    key = (pair[0], pair[1].lower())
    if key in found:
        return False
    found[key] = pair[1]
    return True


def is_busy(error: BaseException) -> bool:
    """The index could not answer in time (a timeout or a server error), as opposed to having nothing."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= 500 or error.code == 429
    return isinstance(error, (urllib.error.URLError, TimeoutError)) and not is_certificate_error(error)


class _Crawl:
    """Reads one index site at a time into `found`. A site too big to count in one go is read one starting letter at a time."""

    def __init__(self, max_pages: int, pause: float, get, sleep, say):
        self.max_pages, self.pause, self.get, self.sleep, self.say = max_pages, pause, get, sleep, say
        self.found: dict[tuple[str, str], str] = {}
        self.coverage = {"pages_read": 0, "pages_total": 0, "ranges_failed": 0}

    def read_range(self, crawl: str, host: str, prefix: str, limit: int) -> tuple[int, int]:
        """Reads a spread of pages for addresses starting host/prefix. Returns (pages read, pages there are)."""
        total = count_pages(crawl, host, self.get, prefix)
        self.coverage["pages_total"] += total  # counted first, so a run stopped part way still reports a sensible share
        chosen = choose_pages(total, limit)
        for page in chosen:
            for url in board_urls(crawl, host, page, self.get, prefix):
                add_slug(self.found, url)
            self.coverage["pages_read"] += 1
            self.sleep(self.pause)
        return len(chosen), total

    def read_split(self, crawl: str, host: str, prefix: str = "", limit: int = 0) -> None:
        for char in PREFIXES:
            part = prefix + char
            before = len(self.found)
            try:
                read, total = self.read_range(crawl, host, part, limit)
            except KeyboardInterrupt:
                raise
            except Exception as error:  # noqa: BLE001
                if is_certificate_error(error):
                    raise
                if not prefix and is_busy(error):
                    self.say(f"  {crawl} {host}/{part}*: too big to count in one go; trying two letters")
                    self.read_split(crawl, host, part, max(1, limit // len(PREFIXES)) if limit else 0)
                else:
                    self.coverage["ranges_failed"] += 1
                    self.say(f"  {crawl} {host}/{part}*: could not read ({str(error)[:80]}); skipped")
                continue
            if read:
                self.say(f"  {crawl} {host}/{part}*: read {read:,} of {total:,} pages, {len(self.found) - before:,} new boards")


def crawl_slugs(crawls: list[str], max_pages: int, pause: float, get=polite_get, sleep=time.sleep, say=print,
                by_letter: bool = False) -> tuple[dict, dict]:
    """(system, lowercase token) -> token, and coverage counts. A site that fails is reported and skipped."""
    work = _Crawl(max_pages, pause, get, sleep, say)
    split_hosts = set(HOSTS) if by_letter else set()
    per_letter = max(1, max_pages // len(PREFIXES)) if max_pages > 0 else 0
    for crawl in crawls:
        for host in HOSTS:
            before = len(work.found)
            try:
                if host not in split_hosts:
                    try:
                        read, total = work.read_range(crawl, host, "", max_pages)
                        say(f"{crawl} {host}: read {read:,} of {total:,} pages, {len(work.found) - before:,} new boards")
                        continue
                    except Exception as error:  # noqa: BLE001
                        if is_certificate_error(error) or not is_busy(error):
                            raise
                        say(f"{crawl} {host}: too big to count in one go ({str(error)[:60]}); reading it one starting letter at a time")
                        split_hosts.add(host)
                work.read_split(crawl, host, "", per_letter)
                say(f"{crawl} {host}: {len(work.found) - before:,} new boards")
            except KeyboardInterrupt:
                say("Stopped. Keeping what was found so far.")
                return work.found, work.coverage
            except Exception as error:  # noqa: BLE001 (one site failing must not lose the others)
                if is_certificate_error(error):
                    raise
                if no_captures(error):
                    say(f"{crawl} {host}: the index has no pages for it; skipped")
                else:
                    say(f"{crawl} {host}: could not read the index ({str(error)[:120]}); skipped")
    return work.found, work.coverage


def slugs_from_file(path: str) -> dict:
    """Board addresses, or "greenhouse:acme" / "greenhouse acme", one per line."""
    found: dict[tuple[str, str], str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(greenhouse|lever|ashby)\s*[: ]\s*([A-Za-z0-9._-]+)", line, re.I)
        if match:
            if valid_token(match.group(2)):
                found.setdefault((match.group(1).lower(), match.group(2).lower()), match.group(2))
        else:
            add_slug(found, line)
    return found


# -------------------------------------------------------------- reading boards

@dataclass
class Check:
    ats: str
    token: str
    name: str = ""
    total: int = 0
    fits: int = 0
    early: int = 0
    sample_title: str = ""
    sample_url: str = ""
    error: str = ""  # "gone" for a board that does not exist, otherwise why it could not be read


def fits_you(job: ats.Job, prefs: Preferences) -> bool:
    """Age is left out on purpose: a scan treats it as a ranking signal."""
    return (filtering.location_ok(job, prefs) and filtering.title_ok(job.title, prefs)
            and not filtering.has_avoided_word(job.title, prefs.avoidTitleWords))


def check_board(system: str, token: str, prefs: Preferences, fetch=ats.fetch_company, sleep=time.sleep) -> Check:
    result = Check(system, token)
    for wait in (1, 4, None):
        try:
            jobs = fetch("", system, token)
            break
        except ats.BoardError as error:
            if "not found" in str(error):
                result.error = "gone"
                return result
            if wait is None:
                result.error = str(error)[:100]
                return result
        except Exception as error:  # noqa: BLE001 (odd data from one board must not stop the run)
            result.error = f"unexpected response ({str(error)[:80]})"
            return result
        sleep(wait)
    result.total = len(jobs)
    result.name = next((j.company for j in jobs if j.company), "") or discovery.pretty_name(token)
    matching = [j for j in jobs if fits_you(j, prefs)]
    result.fits = len(matching)
    result.early = sum(1 for j in matching if filtering.names_early_career(j.title, prefs))
    best = next((j for j in matching if filtering.names_early_career(j.title, prefs)), matching[0] if matching else None)
    if best:
        result.sample_title, result.sample_url = best.title, best.url
    return result


def check_all(pairs: list[tuple[str, str]], prefs: Preferences, workers: int, fetch=ats.fetch_company, sleep=time.sleep,
              say=print) -> list[Check]:
    checks: list[Check] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, check in enumerate(pool.map(lambda p: check_board(p[0], p[1], prefs, fetch, sleep), pairs), 1):
            checks.append(check)
            if index % 500 == 0:
                say(f"  checked {index:,} of {len(pairs):,} boards")
    return checks


# ------------------------------------------------------------------- the plan

@dataclass
class Plan:
    add: list[DiscoveredCompany]
    update: list[DiscoveredCompany]  # existing harvested boards: refreshed, turned off, or turned back on
    skipped_empty: int = 0
    gone: int = 0
    unreachable: int = 0


def make_plan(checks: list[Check], existing: dict[str, DiscoveredCompany], now: str, min_fits: int, max_add: int) -> Plan:
    plan = Plan([], [])
    fresh: list[tuple[Check, DiscoveredCompany]] = []
    for check in checks:
        key = f"{check.ats}:{check.token}"
        old = existing.get(key.lower())
        if check.error == "gone":
            plan.gone += 1
            if old and old.origin == "harvest" and old.status == "active":
                plan.update.append(old.model_copy(update={"status": "ignored", "note": "Board not found", "lastSeenAt": now}))
            continue
        if check.error:
            plan.unreachable += 1
            continue
        if old:
            if old.origin != "harvest":
                continue
            if check.fits >= min_fits and old.status == "ignored" and old.note == AUTO_OFF:
                plan.update.append(old.model_copy(update={"status": "active", "note": "", "hits": check.fits, "lastSeenAt": now}))
            elif check.fits >= min_fits and old.status == "active":
                plan.update.append(old.model_copy(update={"hits": check.fits, "lastSeenAt": now, "sampleTitle": check.sample_title,
                                                          "sampleUrl": check.sample_url}))
            elif check.fits < min_fits and old.status == "active":
                plan.update.append(old.model_copy(update={"status": "ignored", "note": AUTO_OFF, "lastSeenAt": now}))
            continue
        if check.fits < min_fits:
            plan.skipped_empty += 1
            continue
        fresh.append((check, DiscoveredCompany(
            companyKey=key, ats=check.ats, token=check.token, name=check.name, status="active", firstSeenAt=now, lastSeenAt=now,
            hits=check.fits, sampleTitle=check.sample_title, sampleUrl=check.sample_url, origin="harvest")))
    fresh.sort(key=lambda item: (-item[0].early, -item[0].fits, item[0].name.lower()))
    plan.add = [company for _, company in fresh[:max_add]]
    return plan


def report(checks: list[Check], plan: Plan, found: int, coverage: dict, rechecked: int, max_add: int) -> str:
    live = [c for c in checks if not c.error]
    lines = [f"{found:,} board names found; {len(checks):,} checked ({len(live):,} answered, {plan.gone:,} no longer exist, "
             f"{plan.unreachable:,} could not be reached)."]
    if coverage.get("pages_total"):
        lines.append(f"Index coverage: {coverage['pages_read']:,} of {coverage['pages_total']:,} pages "
                     f"({100 * coverage['pages_read'] // max(coverage['pages_total'], 1)}%). Raise --max-pages to cover more.")
    lines.append(f"{plan.skipped_empty:,} boards have no role that fits you right now.")
    kinds = {s: sum(1 for c in plan.add if c.ats == s) for s in SYSTEMS}
    lines.append(f"To add: {len(plan.add):,} boards ({', '.join(f'{n} {s}' for s, n in kinds.items())})"
                 + (f"; more qualified than --max-add {max_add}" if len(plan.add) >= max_add else "") + ".")
    if rechecked:
        off = sum(1 for c in plan.update if c.status == "ignored")
        lines.append(f"Boards added before: {rechecked:,} rechecked, {off} turned off, "
                     f"{sum(1 for c in plan.update if c.status == 'active')} kept or turned back on.")
    lines.append("\nBoards with the most fitting roles:")
    for company in sorted(plan.add, key=lambda c: -c.hits)[:25]:
        lines.append(f"  {company.hits:>3}  {company.name[:34]:<34} {company.ats:<10} {company.sampleTitle[:50]}")
    return "\n".join(lines)


# ------------------------------------------------------------------------ main

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", "--pipeline-table", dest="table", required=True, help="name of the pipeline DynamoDB table")
    parser.add_argument("--profile", default="me")
    parser.add_argument("--yes", action="store_true", help="save the boards (without it nothing is changed)")
    parser.add_argument("--crawls", type=int, default=2, help="how many of the newest Common Crawl crawls to read (default 2)")
    parser.add_argument("--max-pages", type=int, default=200,
                        help="index pages to read per site and crawl, spread across the index; 0 reads them all (default 200)")
    parser.add_argument("--by-letter", action="store_true",
                        help="read each site one starting letter at a time (used on its own when a site is too big to count)")
    parser.add_argument("--pause", type=float, default=0.5, help="seconds between index requests (default 0.5)")
    parser.add_argument("--slugs-file", default="harvest-slugs.json", help="where the names found are saved (default harvest-slugs.json)")
    parser.add_argument("--skip-crawl", action="store_true", help="use the names already in --slugs-file instead of asking the index")
    parser.add_argument("--from-file", help="also use board addresses or 'greenhouse:acme' names from this file, one per line")
    parser.add_argument("--min-fits", type=int, default=1, help="fitting roles a board needs to be kept (default 1)")
    parser.add_argument("--max-add", type=int, default=1500, help="most boards to add in one run (default 1500)")
    parser.add_argument("--recheck", action="store_true", help="also recheck the boards this script added before")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--ca-bundle", default="", help="a file of trusted certificates, if your computer's own list is out of date")
    args = parser.parse_args()
    global CA_BUNDLE
    CA_BUNDLE = args.ca_bundle

    os.environ["PIPELINE_TABLE"] = args.table
    from app import store  # noqa: E402 (needs the table name set first)

    prefs = store.get_preferences(args.profile)
    if not prefs.locations:
        sys.exit("Add at least one location under Preferences first; a board only counts when it has roles in a place you listed.")
    watch = {f"{c.ats}:{c.boardToken}".lower() for c in prefs.watchlist if c.boardToken}
    existing = {c.companyKey.lower(): c for c in store.list_discovered(args.profile)}

    found: dict[tuple[str, str], str] = {}
    coverage: dict = {}
    if args.skip_crawl:
        data = json.loads(Path(args.slugs_file).read_text(encoding="utf-8"))
        found = {(s, t.lower()): t for s, t in data["slugs"]}
        print(f"Loaded {len(found):,} names from {args.slugs_file}.")
    else:
        try:
            crawls = latest_crawls(args.crawls, polite_get)
            print(f"Reading the Common Crawl index ({', '.join(crawls)}). This is slow on purpose; Ctrl+C keeps what it has.")
            found, coverage = crawl_slugs(crawls, args.max_pages, args.pause, polite_get, by_letter=args.by_letter)
        except (urllib.error.URLError, ssl.SSLError) as error:
            if is_certificate_error(error):
                sys.exit(explain_certificate_error(error))
            sys.exit(f"Could not reach the Common Crawl index ({str(getattr(error, 'reason', error))[:140]}). Try again later, "
                     "or use --from-file with names from elsewhere.")
        Path(args.slugs_file).write_text(json.dumps({"crawls": crawls, "slugs": [[system, found[(system, low)]] for system, low in found]}),
                                         encoding="utf-8")
        print(f"Saved {len(found):,} names to {args.slugs_file}.")
    if args.from_file:
        extra = slugs_from_file(args.from_file)
        found.update({k: v for k, v in extra.items() if k not in found})
        print(f"Added {len(extra):,} names from {args.from_file}.")
    if not found:
        sys.exit("No board names were found. The index may be busy; try again later, or use --from-file with names from elsewhere.")

    pairs = [(system, token) for (system, low), token in found.items()
             if f"{system}:{low}" not in watch and f"{system}:{low}" not in existing]
    again = [(c.ats, c.token) for c in existing.values() if c.origin == "harvest"] if args.recheck else []
    print(f"Checking {len(pairs):,} new boards" + (f" and {len(again):,} added before" if again else "") + "...")
    checks = check_all(pairs + again, prefs, args.workers, ats.fetch_company)
    now = datetime.now(timezone.utc).isoformat()
    plan = make_plan(checks, existing, now, args.min_fits, args.max_add)
    print("\n" + report(checks, plan, len(found), coverage, len(again), args.max_add))
    if not args.yes:
        print("\nNothing was saved. Run again with --yes to add these boards.")
        return
    for company in plan.add + plan.update:
        store.put_discovered(args.profile, company)
    print(f"\nSaved {len(plan.add):,} new boards and updated {len(plan.update):,}. The next scan reads them.")


if __name__ == "__main__":
    main()
