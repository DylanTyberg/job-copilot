"""Picks the facts worth showing the model for one posting.

Sending the whole fact bank on every call makes each call dearer as the bank grows. Instead the model gets
a short profile card plus the handful of facts that match the posting: tag hits count most, then
organization and title words. If too few match, the list is padded with your strongest general facts.
"""
import re

from app.models import WANT_TYPES, Fact

from .ranking import phrase_in

DEFAULT_K = 12
MAX_WANTS = 12
MIN_FACTS = 6
_TYPE_ORDER = {"experience": 0, "project": 1, "achievement": 2, "skill": 3, "education": 4, "story": 5}
_STOP = {"with", "from", "that", "this", "their", "into", "using", "over", "and", "the", "for", "built", "have"}


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9+#.]+", text.lower()) if len(w) >= 4 and w not in _STOP]


def relevance(fact: Fact, text: str) -> int:
    score = 0
    for tag in fact.tags:
        if phrase_in(text, tag):
            score += 3
    if fact.org and phrase_in(text, fact.org):
        score += 2
    for word in set(_words(fact.title)):
        if phrase_in(text, word):
            score += 1
    return score


def evidence(facts: list[Fact]) -> list[Fact]:
    """What you have done: experience, projects, skills... Only these may back a claim about you."""
    return [f for f in facts if f.type not in WANT_TYPES]


def wants(facts: list[Fact], limit: int = MAX_WANTS) -> list[Fact]:
    """Your goals, preferences and interests. All of them go to the scoring model every time (a goal rarely shares
    words with a posting, so matching on the posting would hide it), newest first, up to the limit."""
    return sorted((f for f in facts if f.type in WANT_TYPES), key=lambda f: f.updatedAt, reverse=True)[:limit]


def select_facts(title: str, description: str, facts: list[Fact], k: int = DEFAULT_K, minimum: int = MIN_FACTS) -> list[Fact]:
    """At most k facts about what you have done, best match first. Always at least `minimum` when the bank has that many."""
    facts = evidence(facts)
    text = f"{title}\n{description}"
    scored = sorted(((relevance(f, text), f) for f in facts), key=lambda p: p[0], reverse=True)
    picked = [f for s, f in scored if s > 0][:k]
    if len(picked) < minimum:
        rest = [f for _, f in scored if f not in picked]
        rest.sort(key=lambda f: f.updatedAt, reverse=True)  # newest first...
        rest.sort(key=lambda f: _TYPE_ORDER.get(f.type, 9))  # ...then experience and projects before skills (stable)
        picked += rest[: minimum - len(picked)]
    return picked
