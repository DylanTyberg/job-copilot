"""Checks that a draft's claims are backed by fact bank entries.

This is the deterministic half of the no-fabrication guarantee:
  1. every claim must cite at least one fact id
  2. every cited id must exist in the fact bank
  3. every number in the claim (40%, 3, 2021) must appear in a cited fact

It does not judge whether a fact truly supports a claim's meaning. That needs a model
and comes later as a second pass on top of these checks.
"""
import re

from .models import Claim, Fact

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return {match.replace(",", "").rstrip(".") for match in _NUMBER.findall(text)}


def _fact_text(fact: Fact) -> str:
    return " ".join([fact.title, fact.text, fact.details, fact.org, fact.startDate, fact.endDate])


def verify_claims(claims: list[Claim], facts_by_id: dict[str, Fact]) -> dict:
    results = []
    for claim in claims:
        problems: list[str] = []
        if not claim.factIds:
            problems.append("cites no facts")
        missing = [fid for fid in claim.factIds if fid not in facts_by_id]
        if missing:
            problems.append(f"unknown fact ids: {', '.join(missing)}")

        cited = [facts_by_id[fid] for fid in claim.factIds if fid in facts_by_id]
        if cited:
            known_numbers: set[str] = set()
            for fact in cited:
                known_numbers |= _numbers(_fact_text(fact))
            unsupported = sorted(_numbers(claim.text) - known_numbers)
            if unsupported:
                problems.append(f"numbers not found in cited facts: {', '.join(unsupported)}")

        results.append(
            {
                "text": claim.text,
                "status": "unsupported" if problems else "supported",
                "problems": problems,
            }
        )
    return {"ok": all(r["status"] == "supported" for r in results), "results": results}
