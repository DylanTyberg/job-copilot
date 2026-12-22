"""Data models for the fact bank and job-search preferences."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

FactType = Literal["experience", "project", "skill", "achievement", "education", "story", "goal", "preference", "interest"]
# What you want, as opposed to what you have done. These guide how a role is judged, but are never claims about you.
WANT_TYPES = ("goal", "preference", "interest")

# "2024" or "2024-03" or empty
_DATE = r"^(\d{4}(-(0[1-9]|1[0-2]))?)?$"


def _stripped(max_length: int, min_length: int = 0):
    """Strip first, then check length, so whitespace-only input fails the minimum."""
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length)]


class FactInput(BaseModel):
    """What you type into the fact form."""

    type: FactType
    title: _stripped(120, 1)
    text: _stripped(1000, 1) = Field(description="The claim, in one or two plain sentences")
    details: _stripped(4000) = ""
    org: _stripped(120) = ""
    startDate: str = Field(default="", pattern=_DATE)
    endDate: str = Field(default="", pattern=_DATE)
    tags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, tags: list[str]) -> list[str]:
        seen: list[str] = []
        for tag in tags:
            cleaned = tag.strip().lower()
            if not cleaned:
                continue
            if len(cleaned) > 40:
                raise ValueError("tags must be 40 characters or fewer")
            if cleaned not in seen:
                seen.append(cleaned)
        return seen


class Fact(FactInput):
    factId: str
    createdAt: str
    updatedAt: str


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


# One DynamoDB item holds all your preferences (400 KB limit); a company takes about 150 bytes, so 1,000 is far from it.
MAX_WATCHLIST = 1000


class WatchCompany(BaseModel):
    name: ShortText
    ats: Literal["greenhouse", "lever", "ashby", "smartrecruiters", "workable", "other"] = "greenhouse"
    boardToken: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""


class BoostWord(BaseModel):
    """A phrase in a job title that moves a posting up (or down) the queue for scoring."""

    word: ShortText
    points: int = Field(ge=-100, le=100)


def default_boosts() -> list["BoostWord"]:
    return [BoostWord(word=w, points=p) for w, p in [
        ("junior", 30), ("entry level", 30), ("new grad", 30), ("early career", 25),
        ("associate", 15), ("engineer i", 15), ("engineer 1", 15),
    ]]


class Weights(BaseModel):
    """Points that rank candidate postings for free, before any model call. Higher goes to the model first."""

    titleBoosts: list[BoostWord] = Field(default_factory=default_boosts, max_length=20)
    # Your first target role earns this many points, the second 3 fewer, and so on.
    targetRole: int = Field(default=15, ge=0, le=100)
    mustHaveEach: int = Field(default=6, ge=0, le=50)
    mustHaveMax: int = Field(default=24, ge=0, le=100)
    niceToHaveEach: int = Field(default=2, ge=0, le=50)
    niceToHaveMax: int = Field(default=8, ge=0, le=100)
    posted2Days: int = Field(default=10, ge=0, le=100)
    posted4Days: int = Field(default=5, ge=0, le=100)
    # Points taken off old postings (not off early-career titles or roles that welcome new graduates).
    older60Days: int = Field(default=10, ge=0, le=100)
    older120Days: int = Field(default=20, ge=0, le=100)
    watchlist: int = Field(default=5, ge=0, le=100)
    # From the entry-level check of the description: roles that welcome new grads move up, roles that ask for years move down.
    levelOpen: int = Field(default=25, ge=0, le=100)
    levelClosed: int = Field(default=25, ge=0, le=100)


class Preferences(BaseModel):
    targetRoles: list[ShortText] = Field(default_factory=list, max_length=30)
    locations: list[ShortText] = Field(default_factory=list, max_length=30)
    remotePreference: Literal["any", "remote", "hybrid", "onsite"] = "any"
    minSalary: int | None = Field(default=None, ge=0, le=10_000_000)
    dealBreakers: list[ShortText] = Field(default_factory=list, max_length=30)
    # Postings whose title contains any of these are skipped before scoring (cheap cost control).
    avoidTitleWords: list[ShortText] = Field(default_factory=list, max_length=40)
    # On: titles that look like software work are considered even when they match none of your target roles
    # (they rank lower). Off: only titles containing every word of a target role are considered.
    broadTitles: bool = True
    # Of the roles scored in a scan, boardShare percent are held for company boards (Greenhouse, Lever, Ashby, Workable,
    # SmartRecruiters), which come with full descriptions, and alertShare percent for job-alert emails (LinkedIn,
    # Jobright). The rest is split evenly between Adzuna and web search. A source that has too few roles hands its slots
    # to the others.
    boardShare: int = Field(default=50, ge=0, le=100)
    alertShare: int = Field(default=25, ge=0, le=100)
    # The most roles from one company that are scored in a single scan. 1 means only each company's best role goes
    # to the model, so a scan covers as many different companies as possible; the rest wait for a later scan.
    perCompany: int = Field(default=1, ge=1, le=10)
    # Read each candidate's description and judge how open it is to new graduates (phrases and years first, then a cheap
    # model for the unclear ones). Results are saved per role, so each role is judged once. Off skips the whole step.
    levelCheck: bool = True
    # Roles whose text asks for more years than this are skipped without a model call. None means no limit.
    maxYearsExperience: int | None = Field(default=None, ge=0, le=30)
    # Postings older than this many days are dropped, except titles that name an early-career program. Postings with no
    # date are kept. None means no limit. Age also moves roles down the ranking (see Weights.older60Days).
    maxPostingAgeDays: int | None = Field(default=None, ge=1, le=365)
    # Extra words mixed into discovery searches ("startup", "new grad"), one search variant per word.
    discoveryKeywords: list[ShortText] = Field(default_factory=list, max_length=8)
    # Technologies and phrases that matter. Found in a posting they add points; "avoid" phrases skip it outright.
    mustHave: list[ShortText] = Field(default_factory=list, max_length=20)
    niceToHave: list[ShortText] = Field(default_factory=list, max_length=30)
    avoidKeywords: list[ShortText] = Field(default_factory=list, max_length=20)
    weights: Weights = Field(default_factory=Weights)
    # Sent with every scoring call: your level, years and strengths in a few sentences.
    profile: str = Field(default="", max_length=800)
    # Outreach: after each scan, find contacts and draft messages for roles at or above this score.
    outreachAuto: bool = True
    outreachMinScore: int = Field(default=75, ge=0, le=100)
    # How the drafts should sound ("plain, warm, no buzzwords") and how they end (name, links).
    outreachStyle: str = Field(default="", max_length=600)
    signature: str = Field(default="", max_length=300)
    watchlist: list[WatchCompany] = Field(default_factory=list, max_length=MAX_WATCHLIST)
    notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _shares_fit_in_100(self):
        # Never fail to load preferences saved before alertShare existed: just keep the two shares within 100.
        if self.boardShare + self.alertShare > 100:
            self.alertShare = 100 - self.boardShare
        return self


class Claim(BaseModel):
    """One statement in a draft, with the fact ids that support it."""

    text: str = Field(min_length=1, max_length=1000)
    factIds: list[str] = Field(default_factory=list, max_length=20)


# ---------------------------------------------------------------- postings

class Reason(BaseModel):
    """Why a posting fits, with the fact ids it relies on."""

    text: str
    factIds: list[str] = Field(default_factory=list)


class Posting(BaseModel):
    postingKey: str
    company: str
    title: str
    location: str = ""
    workplace: Literal["remote", "hybrid", "onsite", ""] = ""
    url: str
    ats: str
    postedAt: str = ""
    salary: str = ""
    score: int = Field(ge=0, le=100)
    summary: str = ""
    reasons: list[Reason] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    status: Literal["new", "tracked", "dismissed"] = "new"
    appId: str | None = None
    firstSeenAt: str
    # Free ranking before scoring: the points and a short note for each signal that earned them.
    points: int = 0
    signals: list[str] = Field(default_factory=list)
    dismissReason: str = ""
    # watchlist: a company you listed. discovered: a board found by search. web: a single posting found by search.
    source: Literal["watchlist", "discovered", "web", "alert", "adzuna"] = "watchlist"
    companyKey: str = ""  # "greenhouse:acme", set for watchlist and discovered boards


DismissReason = Literal["too_senior", "wrong_stack", "wrong_location", "not_interested", "other"]


class DismissInput(BaseModel):
    reason: DismissReason = "other"


class ScanStatus(BaseModel):
    state: Literal["idle", "running", "done", "error"] = "idle"
    startedAt: str = ""
    finishedAt: str = ""
    companies: int = 0
    postingsSeen: int = 0
    candidates: int = 0
    scored: int = 0
    skipped: int = 0
    strong: int = 0
    searches: int = 0
    newCompanies: int = 0
    webResults: int = 0
    # Where the postings went: how many each free filter dropped, and the most common dropped titles or places.
    funnel: dict[str, int] = Field(default_factory=dict)
    dropped: dict[str, list[str]] = Field(default_factory=dict)
    # Money is kept in millionths of a dollar (whole numbers), because DynamoDB does not store floats.
    spentMicros: int = 0  # model cost of this scan
    monthSpentMicros: int = 0  # filled in when the status is read, not stored
    monthBudgetMicros: int = 0  # same
    warnings: list[str] = Field(default_factory=list)


class DiscoveredCompany(BaseModel):
    """A job board found by search. 'active' boards are scanned every run."""

    companyKey: str  # "greenhouse:acme"
    ats: Literal["greenhouse", "lever", "ashby", "smartrecruiters", "workable"]
    token: str
    name: str
    status: Literal["active", "watched", "ignored"] = "active"
    firstSeenAt: str
    lastSeenAt: str
    hits: int = 1
    sampleTitle: str = ""
    sampleUrl: str = ""
    note: str = ""
    # search: found by web search, counted against the tracking limit. harvest: found by scripts/harvest_boards.py.
    origin: Literal["search", "harvest"] = "search"


# ------------------------------------------------------------ applications

STAGES = ("saved", "applied", "screen", "interview", "offer", "rejected", "withdrawn")
Stage = Literal["saved", "applied", "screen", "interview", "offer", "rejected", "withdrawn"]

HttpUrl = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=r"^(https?://\S+)?$")]


class ApplicationInput(BaseModel):
    company: _stripped(120, 1)
    title: _stripped(160, 1)
    url: HttpUrl = ""
    stage: Stage = "saved"
    notes: _stripped(4000) = ""


class StageEvent(BaseModel):
    stage: Stage
    at: str
    source: Literal["manual", "email", "scout"] = "manual"


class Application(ApplicationInput):
    appId: str
    postingKey: str | None = None
    createdAt: str
    updatedAt: str
    history: list[StageEvent] = Field(default_factory=list)


# -------------------------------------------------------------------- mail

MailCategory = Literal[
    "application_received", "interview_invite", "assessment", "rejection", "offer",
    "recruiter_outreach", "status_update", "other_job_related", "not_job_related",
]


class MailItem(BaseModel):
    """What the mail processor made of one email. The raw email itself is not kept here."""

    mailId: str
    receivedAt: str
    sender: str = ""
    subject: str = ""
    category: MailCategory = "other_job_related"
    summary: str = ""
    company: str = ""
    jobTitle: str = ""
    appId: str | None = None
    stage: Stage | None = None  # the stage this email suggests
    # applied: the stage change was made (by the processor or by you). review: waiting for you.
    status: Literal["applied", "review", "dismissed", "ignored"] = "review"
    note: str = ""
    actionNeeded: bool = False
    deadline: str = ""
    confidence: Literal["low", "medium", "high"] = "medium"


# ------------------------------------------------------------------- briefs

class SourcedPoint(BaseModel):
    """A statement about the company and the numbers of the sources it comes from."""

    text: str
    sources: list[int] = Field(default_factory=list)


class BriefSource(BaseModel):
    n: int
    title: str = ""
    url: str


class ExpectedQuestion(BaseModel):
    question: str
    tip: str = ""


class BriefRequest(BaseModel):
    company: _stripped(120, 1)
    role: _stripped(160) = ""
    appId: str | None = None


class Brief(BaseModel):
    """Prep brief for one company. Company statements cite numbered web sources; fit points cite fact ids."""

    briefId: str  # a slug of the company name, so there is one brief per company
    company: str
    role: str = ""
    appId: str | None = None
    trigger: Literal["manual", "stage"] = "manual"
    status: Literal["running", "ready", "failed"] = "running"
    requestedAt: str
    finishedAt: str = ""
    error: str = ""
    summary: str = ""
    product: list[SourcedPoint] = Field(default_factory=list)
    news: list[SourcedPoint] = Field(default_factory=list)
    engineering: list[SourcedPoint] = Field(default_factory=list)
    interviewProcess: list[SourcedPoint] = Field(default_factory=list)
    whyYouFit: list[Reason] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    questionsToExpect: list[ExpectedQuestion] = Field(default_factory=list)
    questionsToAsk: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    sources: list[BriefSource] = Field(default_factory=list)
    searches: int = 0
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- outreach

ContactKind = Literal["recruiter", "hiring_manager", "leader", "engineer", "other"]


class Contact(BaseModel):
    """A professional contact at the company. Names, titles and emails come from Hunter or a public web page."""

    name: str
    title: str = ""
    kind: ContactKind = "other"
    email: str = ""  # a business address, only if Hunter returned one
    emailConfidence: int = Field(default=0, ge=0, le=100)
    emailVerified: bool = False
    profileUrl: str = ""  # a public professional profile, http(s) only
    source: Literal["hunter", "web"] = "hunter"
    sourceUrl: str = ""


class OutreachDraft(BaseModel):
    contactName: str = ""  # empty means a general message with no named person
    contactTitle: str = ""
    email: str = ""
    profileUrl: str = ""
    subject: str
    body: str  # the whole email: greeting, text, signature
    linkedinNote: str = ""  # a short connection note (300 characters or fewer)
    factIds: list[str] = Field(default_factory=list)
    angle: str = ""  # one line on what the message leans on


OutreachHandled = Literal["new", "contacted", "skipped"]


class Outreach(BaseModel):
    """Contacts and draft messages for one posting. Drafts are never sent by the app."""

    outreachId: str
    postingKey: str
    company: str
    title: str
    url: str = ""
    score: int = 0
    status: Literal["running", "ready", "failed"] = "running"
    handled: OutreachHandled = "new"  # what you did with it
    trigger: Literal["scan", "manual"] = "scan"
    contactSource: Literal["hunter", "web", "none"] = "none"
    contacts: list[Contact] = Field(default_factory=list)
    drafts: list[OutreachDraft] = Field(default_factory=list)
    requestedAt: str
    finishedAt: str = ""
    error: str = ""
    attempts: int = 0
    costMicros: int = 0
    warnings: list[str] = Field(default_factory=list)


class OutreachStart(BaseModel):
    postingKey: str = Field(min_length=1, max_length=300)


class OutreachUpdate(BaseModel):
    handled: OutreachHandled


# ---------------------------------------------------------------- try a posting

class TryRequest(BaseModel):
    """Score one posting on demand, to see what the agent thinks and tune your facts and preferences."""

    url: _stripped(2000) = ""
    text: _stripped(20000) = ""
    company: _stripped(120) = ""
    title: _stripped(160) = ""

    @field_validator("url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        if value and not re.fullmatch(r"https?://\S+", value):
            raise ValueError("must start with http:// or https://")
        return value

    @model_validator(mode="after")
    def _needs_something(self):
        if not self.url and len(self.text) < 40:
            raise ValueError("give a posting URL, or paste at least a few lines of the posting")
        return self


# ------------------------------------------------------------------ examples

MAX_POINTS = 8
MAX_POINT_CHARS = 160


def _clean_points(values: list[str]) -> list[str]:
    """One short line per point: trimmed, blanks and repeats dropped, at most MAX_POINTS kept."""
    out: list[str] = []
    for value in values:
        line = re.sub(r"\s+", " ", str(value)).strip().lstrip("+-–• ").strip()[:MAX_POINT_CHARS]
        if line and line not in out:
            out.append(line)
    return out[:MAX_POINTS]


class ExampleCreate(TryRequest):
    """A posting you found yourself and scored yourself. The agent scores it too, so the two can be compared."""

    yourScore: int = Field(ge=0, le=100)
    # Why you gave that score, tagged: what is good about the role and what is bad about it.
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    note: _stripped(300) = ""  # anything else, for what does not fit as a pro or a con

    _clean = field_validator("pros", "cons")(lambda cls, value: _clean_points(value))


class ExampleUpdate(BaseModel):
    yourScore: int = Field(ge=0, le=100)
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    note: _stripped(300) = ""

    _clean = field_validator("pros", "cons")(lambda cls, value: _clean_points(value))


class Example(BaseModel):
    exampleId: str
    company: str = ""
    title: str = ""
    url: str = ""
    location: str = ""
    workplace: str = ""
    yourScore: int = Field(ge=0, le=100)
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    note: str = ""
    # The posting text is kept so the agent can score it again later without fetching a page that may be gone.
    text: str = ""
    # Sent instead of the text in lists: how much posting text was kept, so thin examples can be flagged.
    textLength: int = 0
    modelScore: int | None = None
    modelSummary: str = ""
    modelReasons: list[Reason] = Field(default_factory=list)
    modelConcerns: list[str] = Field(default_factory=list)
    dealBreaker: bool = False
    # What a scan would skip for free (title, place, years...). Empty means it would reach the model.
    wouldBeSkipped: list[str] = Field(default_factory=list)
    createdAt: str
    scoredAt: str = ""


# ------------------------------------------------------------------- alerts

class AlertJob(BaseModel):
    """One role read from a job-alert email (LinkedIn or Jobright), waiting for the next scan."""

    key: str  # "linkedin:4502466091" or "jobright:<id>"
    source: Literal["linkedin", "jobright"]
    company: str
    title: str
    location: str = ""
    salary: str = ""
    url: str  # rebuilt from the job id; no tracking or sign-in tokens
    matchPct: int | None = None  # Jobright's own match percentage
    receivedAt: str = ""
