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

log = logging.getLogger(__name__)

MAX_FACTS_IN_PROMPT = 150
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
- Judge seniority and years of experience against the candidate's actual history in the facts.
- Some postings come from a web search and may lack a company name or a clean title. Fill in company and \
jobTitle from the page text when they are missing.
- If the page is not a single open job posting (a list of jobs, a closed or expired role, an article), set \
notAPosting to true and score 0.

Rules for reasons:
- Every reason must be about the candidate and cite at least one fact id from the list.
- Use only fact ids that appear in the list. Never invent facts or ids.
- A reason may state a number only if that number appears in the cited facts.
- Give 2 to 4 reasons. Put gaps, risks and unknowns in concerns instead.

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


def _facts_block(facts: list[Fact]) -> str:
    if not facts:
        return "(The fact bank is empty. Score generally and say so in concerns.)"
    lines = []
    for fact in facts[:MAX_FACTS_IN_PROMPT]:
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
            f"Notes: {prefs.notes or 'none'}",
        ]
    )


def build_prompt(job: Job, prefs: Preferences, facts: list[Fact]) -> str:
    posting = [
        f"Company: {job.company or '(not extracted, see the text)'}",
        f"Title: {job.title}",
        f"Location: {job.location or 'not stated'}",
        f"Workplace: {job.workplace or 'not stated'}",
    ]
    if job.salary:
        posting.append(f"Pay: {job.salary}")
    return (
        f"<preferences>\n{_prefs_block(prefs)}\n</preferences>\n\n"
        f"<fact_bank>\n{_facts_block(facts)}\n</fact_bank>\n\n"
        f"<posting>\n" + "\n".join(posting) + f"\n\n{job.description or '(no description available)'}\n</posting>"
    )


def _tool_input(response: dict) -> dict | None:
    for block in response.get("output", {}).get("message", {}).get("content", []):
        if "toolUse" in block and block["toolUse"].get("name") == TOOL_NAME:
            return block["toolUse"].get("input")
    return None


def score_job(client, model_id: str, job: Job, prefs: Preferences, facts: list[Fact]) -> Scored:
    """Raises on model or parsing failure; the caller counts those as warnings and moves on."""
    response = client.converse(
        modelId=model_id,
        system=[{"text": SYSTEM}],
        messages=[{"role": "user", "content": [{"text": build_prompt(job, prefs, facts)}]}],
        inferenceConfig={"maxTokens": 1500},
        toolConfig={"tools": [{"toolSpec": TOOL_SPEC}], "toolChoice": {"tool": {"name": TOOL_NAME}}},
    )
    raw = _tool_input(response)
    if raw is None:
        raise ValueError("model did not return an assessment")
    try:
        assessment = Assessment(**raw)
    except ValidationError as error:
        raise ValueError(f"unusable assessment: {error.errors()[0]['msg']}") from error

    # Drop reasons the fact bank doesn't back. The score stays as the model gave it.
    by_id = {fact.factId: fact for fact in facts}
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
    return Scored(assessment=assessment, dropped_reasons=dropped)
