"""Scores one posting against the candidate's preferences and fact bank with a Bedrock model.

The model must answer through a forced tool call, so the output is structured. Every reason has to
cite fact ids, and reasons that fail the deterministic grounding check are dropped before saving.
"""
import logging
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError

from app.grounding import verify_claims
from app.models import Claim, Fact, Preferences, Reason

from .ats import Job
from .retrieval import evidence, select_facts, wants as pick_wants

log = logging.getLogger(__name__)

DESCRIPTION_CHARS = 4000
# Past these markers a posting is boilerplate (equal-opportunity text, benefits lists), so it is cut off.
_BOILERPLATE = ("equal opportunity", "equal employment", "is an equal", "we are an equal", "eeo statement",
                "reasonable accommodation", "benefits include", "what we offer", "perks")
TOOL_NAME = "submit_assessment"

SYSTEM = """You assess how well one job posting fits one candidate. You are given the candidate's job \
search preferences and their fact bank (each fact has an id). Be honest and calibrated; the candidate \
would rather skip a mediocre role than waste time on it.

Scoring:
- 90-100: excellent fit, apply right away
- 70-89: strong fit, worth applying
- 50-69: possible, with real gaps or unknowns
- 0-49: weak fit
- If the posting violates a deal breaker, set dealBreaker to true and score 20 or lower.
- Judge seniority and years of experience against the candidate's actual history in the facts, and \
against what the posting itself asks for.
- The candidate_wants block lists what the candidate is looking for (goals, preferences, interests). A role \
that serves one is a plus; a role that conflicts with one is a concern. Cite their ids like other facts. \
They are wishes, not experience: never treat a want as evidence that the candidate can do something.
- Judge only from the posting text, the candidate's preferences and the facts. Do not use what you believe \
about the company, its reputation or its usual hiring habits (never write things like "this company \
famously requires..."). If the posting does not state a requirement, treat it as unknown, not as a gap.
- Some postings come from a web search and may lack a company name or a clean title. Fill in company and \
jobTitle from the page text when they are missing.
- If the page is not a single open job posting (a list of jobs, a closed or expired role, an article), set \
notAPosting to true and score 0.

Rules for reasons:
- Every reason must be about the candidate and cite at least one fact id from the list.
- Use only fact ids that appear in the list. Never invent facts or ids.
- A reason may state a number only if that number appears in the cited facts.
- Give 2 or 3 reasons, each under 25 words. Put gaps, risks and unknowns in concerns instead \
(at most 3, each under 20 words). The summary is one sentence under 30 words.
- You are shown only the facts most relevant to this posting, not the whole fact bank. Never say the \
candidate lacks a skill just because no listed fact mentions it; say "not shown" or leave it out.

Always answer by calling the submit_assessment tool."""

TOOL_SPEC = {
    "name": TOOL_NAME,
    "description": "Submit the assessment of this posting for this candidate.",
    "inputSchema": {
        "json": {
            "type": "object",
            "properties": {
                "score": {"type": "integer", "minimum": 0, "maximum": 100},
                "summary": {"type": "string", "description": "One sentence: what the role is and how it fits."},
                "reasons": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "factIds": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["text", "factIds"],
                    },
                },
                "concerns": {"type": "array", "items": {"type": "string"}},
                "dealBreaker": {"type": "boolean"},
                "company": {"type": "string", "description": "Only when the posting's company is not stated above."},
                "jobTitle": {"type": "string", "description": "Only when the posting's title is not clean above."},
                "notAPosting": {"type": "boolean"},
            },
            "required": ["score", "summary", "reasons", "concerns", "dealBreaker"],
        }
    },
}


class ModelCallError(ValueError):
    """The model answered but the answer was unusable. It still cost tokens, so the usage rides along."""

    def __init__(self, message: str, usage: dict | None = None):
        super().__init__(message)
        self.usage = usage or {}


class Assessment(BaseModel):
    score: int = Field(ge=0, le=100)
    summary: str = ""
    reasons: list[Reason] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    dealBreaker: bool = False
    company: str = ""
    jobTitle: str = ""
    notAPosting: bool = False


@dataclass
class Scored:
    assessment: Assessment
    dropped_reasons: int = 0
    notes: list[str] = field(default_factory=list)
    shown: list[Fact] = field(default_factory=list)  # the facts the model was shown
    usage: dict = field(default_factory=dict)  # Bedrock token usage, for cost tracking


def _facts_block(facts: list[Fact]) -> str:
    if not facts:
        return "(The fact bank is empty. Score generally and say so in concerns.)"
    lines = []
    for fact in facts:
        who = f" @ {fact.org}" if fact.org else ""
        dates = f" ({fact.startDate}-{fact.endDate or 'present'})" if fact.startDate else ""
        lines.append(f"[{fact.factId}] {fact.type}: {fact.title}{who}{dates}. {fact.text[:400]}")
    return "\n".join(lines)


def _prefs_block(prefs: Preferences) -> str:
    salary = f"${prefs.minSalary:,}" if prefs.minSalary else "not set"
    return "\n".join(
        [
            f"Target roles: {', '.join(prefs.targetRoles) or 'not set'}",
            f"Locations: {', '.join(prefs.locations) or 'not set'}",
            f"Remote preference: {prefs.remotePreference}",
            f"Minimum salary: {salary}",
            f"Deal breakers: {'; '.join(prefs.dealBreakers) or 'none'}",
            f"Must-have technologies: {', '.join(prefs.mustHave) or 'none'}",
            f"Nice-to-have technologies: {', '.join(prefs.niceToHave) or 'none'}",
            f"Notes: {prefs.notes or 'none'}",
        ]
    )


def trim_description(text: str, limit: int = DESCRIPTION_CHARS) -> str:
    """Cuts the boilerplate tail (equal-opportunity text, benefits) and caps the length."""
    text = text or ""
    lower = text.lower()
    cut = min((i for i in (lower.find(m, 1200) for m in _BOILERPLATE) if i != -1), default=len(text))
    return text[: min(cut, limit)].rstrip()


def _wants_block(wants: list[Fact]) -> str:
    if not wants:
        return ""
    lines = [f"[{w.factId}] {w.type}: {w.title}. {w.text[:400]}" for w in wants]
    return "<candidate_wants>\n" + "\n".join(lines) + "\n</candidate_wants>\n\n"


def build_prompt(job: Job, prefs: Preferences, facts: list[Fact], total_facts: int | None = None,
                 wants: list[Fact] | None = None) -> str:
    """`facts` are the ones to show; `total_facts` is the size of the whole bank, so the model knows it sees a part.
    `wants` are the candidate's goals and preferences, always shown."""
    posting = [
        f"Company: {job.company or '(not extracted, see the text)'}",
        f"Title: {job.title}",
        f"Location: {job.location or 'not stated'}",
        f"Workplace: {job.workplace or 'not stated'}",
    ]
    if job.ats == "alert":
        posting.append("Source: a job-alert email. Only the title, company, place and pay are known. Judge from those, "
                       "and say in concerns that the full posting was not seen.")
    elif job.ats == "adzuna":
        posting.append("Source: a job search listing. Only the title, company, place, pay and a short excerpt of the "
                       "description are known. Judge from those, and say in concerns that the full posting was not seen.")
    if job.salary:
        posting.append(f"Pay: {job.salary}")
    profile = f"<profile>\n{prefs.profile.strip()}\n</profile>\n\n" if prefs.profile.strip() else ""
    shown = f"{len(facts)} of {total_facts}" if total_facts is not None and total_facts > len(facts) else str(len(facts))
    return (
        f"{profile}<preferences>\n{_prefs_block(prefs)}\n</preferences>\n\n"
        f"<fact_bank shown=\"{shown}\">\n{_facts_block(facts)}\n</fact_bank>\n\n"
        f"{_wants_block(wants or [])}"
        f"<posting>\n" + "\n".join(posting) + f"\n\n{trim_description(job.description) or '(no description available)'}\n</posting>"
    )


def _tool_input(response: dict) -> dict | None:
    for block in response.get("output", {}).get("message", {}).get("content", []):
        if "toolUse" in block and block["toolUse"].get("name") == TOOL_NAME:
            return block["toolUse"].get("input")
    return None


def score_job(client, model_id: str, job: Job, prefs: Preferences, facts: list[Fact]) -> Scored:
    """Raises on model or parsing failure; the caller counts those as warnings and moves on.

    `facts` is the whole fact bank. Of what you have done, only the facts relevant to this posting are shown to the
    model; your goals and preferences are always shown.
    """
    shown = select_facts(job.title, job.description, facts)
    wanted = pick_wants(facts)
    response = client.converse(
        modelId=model_id,
        system=[{"text": SYSTEM}],
        messages=[{"role": "user", "content": [{"text": build_prompt(job, prefs, shown, total_facts=len(evidence(facts)), wants=wanted)}]}],
        inferenceConfig={"maxTokens": 900},
        toolConfig={"tools": [{"toolSpec": TOOL_SPEC}], "toolChoice": {"tool": {"name": TOOL_NAME}}},
    )
    usage = response.get("usage") or {}
    raw = _tool_input(response)
    if raw is None:
        raise ModelCallError("model did not return an assessment", usage)
    try:
        assessment = Assessment(**raw)
    except ValidationError as error:
        raise ModelCallError(f"unusable assessment: {error.errors()[0]['msg']}", usage) from error

    # Drop reasons the shown facts don't back. The score stays as the model gave it.
    by_id = {fact.factId: fact for fact in [*shown, *wanted]}
    claims = [Claim(text=r.text[:1000], factIds=r.factIds[:20]) for r in assessment.reasons if r.text.strip()]
    verdict = verify_claims(claims, by_id)
    kept = [
        Reason(text=claim.text, factIds=claim.factIds)
        for claim, result in zip(claims, verdict["results"])
        if result["status"] == "supported"
    ]
    dropped = len(assessment.reasons) - len(kept)
    if dropped:
        log.info("dropped %d ungrounded reasons for %s", dropped, job.key)
    assessment.reasons = kept
    return Scored(assessment=assessment, dropped_reasons=dropped, shown=[*shown, *wanted], usage=usage)
