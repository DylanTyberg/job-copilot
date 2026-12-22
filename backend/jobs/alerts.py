"""Roles from job-alert emails (LinkedIn, Jobright), turned into plain records the scout can use.

The emails are untrusted text. Nothing in them is followed or executed: this module only reads a title, a company,
a place and one link per role, and the scout then treats those like any other posting. Links are rebuilt from the
job id (`linkedin.com/jobs/view/<id>`, `jobright.ai/jobs/info/<id>`) so the tracking and sign-in tokens that alert
emails carry in their links are never stored.
"""
import re
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from html.parser import HTMLParser

from app.models import AlertJob

from . import filtering
from .ats import Job, html_to_text

MAX_PER_EMAIL = 60

_LINKEDIN_ID = re.compile(r"^https://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/(\d{6,14})(?:[/?]|$)")
_JOBRIGHT_ID = re.compile(r"^https://(?:www\.)?jobright\.ai/jobs/info/([A-Za-z0-9]{8,40})(?:[/?]|$)")
_SALARY = re.compile(r"^(?:(?:from|up to)\s+)?\$\s?[\d.,]+\s?[KkMm]?\b", re.I)
_PLACE = re.compile(r"[A-Za-z .'\-]+, [A-Z]{2}\b|remote|united states|hybrid|on-?site|anywhere|area$", re.I)

# Lines in an alert that are about LinkedIn, not about the role.
_LINKEDIN_NOISE = re.compile(
    r"^(this company is actively hiring|apply with resume|easy apply|actively recruiting|promoted|be an early applicant|"
    r"\d+\s+(school\s+)?alumni|\d+\s+(connection|connections|applicants?)|new jobs from your other alerts|"
    r"fast growing)",
    re.I,
)
_LINKEDIN_STOP = re.compile(r"^(see all jobs|edit alert|manage alerts|stand out|hi\s)", re.I)


def sender_kind(sender: str) -> str | None:
    """'linkedin' or 'jobright' for the sending domains of their job alerts, else None."""
    address = parseaddr(sender)[1].lower()
    domain = address.rsplit("@", 1)[-1]
    if domain == "linkedin.com" and ("job" in address.split("@")[0]):
        return "linkedin"
    if domain == "jobright.ai":
        return "jobright"
    return None


def linkedin_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}/"


def jobright_url(job_id: str) -> str:
    return f"https://jobright.ai/jobs/info/{job_id}"


# ------------------------------------------------------------------ linkedin

def parse_linkedin(text: str) -> list[AlertJob]:
    """Reads the plain-text part: each role is a few lines (title, company, place, extras) and a `View job:` link."""
    jobs: list[AlertJob] = []
    block: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.fullmatch(r"-{10,}", line) or _LINKEDIN_STOP.match(line):
            block = []
            continue
        if line.lower().startswith("view job:"):
            match = _LINKEDIN_ID.match(line.split(":", 1)[1].strip().replace("http://", "https://"))
            core = [ln for ln in block if "<" not in ln and not ln.lower().startswith("http") and not _LINKEDIN_NOISE.match(ln)]
            block = []
            if not match or len(core) < 2:
                continue
            salary = next((ln for ln in core[2:] if _SALARY.match(ln)), "")
            jobs.append(AlertJob(
                key=f"linkedin:{match.group(1)}", source="linkedin", title=core[0][:160], company=core[1][:120],
                location=(core[2] if len(core) > 2 and not _SALARY.match(core[2]) else "")[:120],
                salary=salary[:60], url=linkedin_url(match.group(1)),
            ))
            continue
        block.append(line)
    return jobs[:MAX_PER_EMAIL]


# ------------------------------------------------------------------ jobright

class _Jobright(HTMLParser):
    """Reads the cards by their element ids (job-section, job-title, job-company-name...), which Jobright keeps stable."""

    FIELDS = {"job-company-name": "company", "job-company-categories": "categories", "job-match-percentage": "match",
              "job-title": "title", "job-tag": "tags", "job-time-posted": "posted"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict] = []
        self._field: str | None = None
        self._tag: str | None = None
        self._depth = 0
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        ident = a.get("id") or ""
        if ident == "job-section":
            self.cards.append({"tags": [], "href": ""})
            return
        if not self.cards:
            return
        if self._field is None and ident in self.FIELDS:
            self._field, self._tag, self._depth, self._buffer = self.FIELDS[ident], tag, 1, []
            return
        if self._field is not None:
            if tag == self._tag:
                self._depth += 1
            if tag == "a" and self._field == "title" and a.get("href") and not self.cards[-1]["href"]:
                self.cards[-1]["href"] = a["href"]

    def handle_endtag(self, tag):
        if self._field is None or tag != self._tag:
            return
        self._depth -= 1
        if self._depth == 0:
            text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
            card = self.cards[-1]
            if self._field == "tags":
                card["tags"].append(text)
            else:
                card.setdefault(self._field, text)
            self._field = None

    def handle_data(self, data):
        if self._field is not None:
            self._buffer.append(data)


def parse_jobright(html: str) -> list[AlertJob]:
    parser = _Jobright()
    parser.feed(html or "")
    jobs: list[AlertJob] = []
    for card in parser.cards:
        match = _JOBRIGHT_ID.match(card.get("href", "").replace("&amp;", "&"))
        title, company = card.get("title", ""), card.get("company", "")
        if not match or not title or not company:
            continue
        tags = [t for t in card["tags"] if t]
        salary = next((t for t in tags if _SALARY.match(t)), "")
        location = next((t for t in tags if not _SALARY.match(t) and "referral" not in t.lower() and _PLACE.search(t)), "")
        percent = re.match(r"(\d{1,3})\s*%", card.get("match", ""))
        jobs.append(AlertJob(
            key=f"jobright:{match.group(1)}", source="jobright", title=title[:160], company=company[:120],
            location=location[:120], salary=salary[:60], url=jobright_url(match.group(1)),
            matchPct=int(percent.group(1)) if percent else None,
        ))
    return jobs[:MAX_PER_EMAIL]


# ---------------------------------------------------------------- the email

def parse_raw(raw: bytes, kind: str) -> list[AlertJob]:
    msg = BytesParser(policy=policy.default).parsebytes(raw)

    def body(*types):
        part = msg.get_body(preferencelist=types)
        try:
            return part.get_content() if part is not None else ""
        except (LookupError, UnicodeDecodeError):
            return ""

    if kind == "linkedin":
        plain = body("plain")
        text = plain if "view job:" in plain.lower() else html_to_text(body("html"))
        return parse_linkedin(text)
    return parse_jobright(body("html"))


# ------------------------------------------------- matching to boards you scan

_SUFFIXES = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "the", "lp", "plc"}


def norm_company(name: str) -> str:
    words = [w for w in filtering._norm(name).split() if w not in _SUFFIXES]
    return " ".join(words)


def _title_words(title: str) -> set[str]:
    return set(filtering._norm(title).split())


def same_role(a_title: str, b_title: str) -> bool:
    a, b = _title_words(a_title), _title_words(b_title)
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= 0.75


def on_known_board(alert: Job, index: dict[str, list[Job]]) -> bool:
    """True when the company's own board (one you scan) lists this role, so the board scan already covers it."""
    return any(same_role(alert.title, job.title) for job in index.get(norm_company(alert.company), []))


def to_job(alert: AlertJob) -> Job:
    return Job(key=alert.key, company=alert.company, title=alert.title, url=alert.url, ats="alert",
               location=alert.location, salary=alert.salary, source="alert")


@dataclass
class Sorted:
    candidates: list[Job] = field(default_factory=list)
    done: list[str] = field(default_factory=list)  # keys with nothing more to do (alert roles are deleted)
    seen: int = 0  # already saved as a posting
    on_boards: int = 0  # the company's own board, which you scan, already lists it
    dropped: int = 0  # failed the free filters
    new: int = 0

    @property
    def counts(self) -> dict[str, int]:
        return {"alerts": self.seen + self.on_boards + self.dropped + self.new, "alerts_on_boards": self.on_boards,
                "alerts_dropped": self.dropped, "alerts_new": self.new}


def role_pair(job: Job) -> tuple[str, str]:
    return norm_company(job.company), " ".join(sorted(_title_words(job.title)))


def sort_jobs(jobs: list[Job], prefs, seen: set[str], index: dict[str, list[Job]], known_pairs: set[tuple[str, str]]) -> Sorted:
    """Roles from outside the boards you scan (job alerts, Adzuna) that are worth scoring.

    Dropped: roles already saved, already on a board you scan (same company, near-same title), or failing the free filters.
    The same role arriving twice (from two sources) is kept once.
    """
    out = Sorted()
    pairs = set(known_pairs)
    for job in jobs:
        pair = role_pair(job)
        if job.key in seen or pair in pairs:
            out.seen += 1
            out.done.append(job.key)
        elif on_known_board(job, index):
            out.on_boards += 1
            out.done.append(job.key)
        elif filtering.reject_reason(job, prefs) is not None:
            out.dropped += 1
            out.done.append(job.key)
        else:
            pairs.add(pair)
            out.new += 1
            out.candidates.append(job)
    return out


def sort_alerts(alerts: list[AlertJob], prefs, seen: set[str], index: dict[str, list[Job]], known_pairs: set[tuple[str, str]]) -> Sorted:
    return sort_jobs([to_job(a) for a in alerts], prefs, seen, index, known_pairs)
