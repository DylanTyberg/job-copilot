"""Data models for the fact bank and job-search preferences."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

FactType = Literal["experience", "project", "skill", "achievement", "education", "story"]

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


class WatchCompany(BaseModel):
    name: ShortText
    ats: Literal["greenhouse", "lever", "ashby", "other"] = "greenhouse"
    boardToken: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""


class Preferences(BaseModel):
    targetRoles: list[ShortText] = Field(default_factory=list, max_length=30)
    locations: list[ShortText] = Field(default_factory=list, max_length=30)
    remotePreference: Literal["any", "remote", "hybrid", "onsite"] = "any"
    minSalary: int | None = Field(default=None, ge=0, le=10_000_000)
    dealBreakers: list[ShortText] = Field(default_factory=list, max_length=30)
    # Postings whose title contains any of these are skipped before scoring (cheap cost control).
    avoidTitleWords: list[ShortText] = Field(default_factory=list, max_length=40)
    # Roles whose text asks for more years than this are skipped without a model call. None means no limit.
    maxYearsExperience: int | None = Field(default=None, ge=0, le=30)
    # Postings older than this many days are ignored. Postings with no date are kept. None means no limit.
    maxPostingAgeDays: int | None = Field(default=None, ge=1, le=365)
    # Extra words mixed into discovery searches ("startup", "new grad"), one search variant per word.
    discoveryKeywords: list[ShortText] = Field(default_factory=list, max_length=8)
    watchlist: list[WatchCompany] = Field(default_factory=list, max_length=100)
    notes: str = Field(default="", max_length=2000)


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
    # watchlist: a company you listed. discovered: a board found by search. web: a single posting found by search.
    source: Literal["watchlist", "discovered", "web"] = "watchlist"
    companyKey: str = ""  # "greenhouse:acme", set for watchlist and discovered boards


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
    warnings: list[str] = Field(default_factory=list)


class DiscoveredCompany(BaseModel):
    """A job board found by search. 'active' boards are scanned every run."""

    companyKey: str  # "greenhouse:acme"
    ats: Literal["greenhouse", "lever", "ashby"]
    token: str
    name: str
    status: Literal["active", "watched", "ignored"] = "active"
    firstSeenAt: str
    lastSeenAt: str
    hits: int = 1
    sampleTitle: str = ""
    sampleUrl: str = ""
    note: str = ""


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
