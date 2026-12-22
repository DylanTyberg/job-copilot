"""Postings you found and scored yourself, scored by the agent too so the two can be compared.

Adding one reads the posting the same way the Try box does, keeps its text, and asks the model for a score.
Rescoring uses the kept text and your current preferences and facts, so after changing either you can see
whether the agent moved closer to you.
"""
from app import store
from app.models import Example, ExampleCreate, Reason, TryRequest

from . import ats, tryit
from .ats import Job

MAX_TEXT = 8000


def _apply(example: Example, result: dict) -> Example:
    a = result["assessment"]
    return example.model_copy(update={
        "company": example.company or result["company"] or "",
        "title": example.title or result["title"] or "",
        "modelScore": 0 if a.get("notAPosting") else a["score"],
        "modelSummary": "That page is not a single open job posting." if a.get("notAPosting") else a["summary"],
        "modelReasons": [] if a.get("notAPosting") else [Reason(**r) for r in a["reasons"]],
        "modelConcerns": a["concerns"],
        "dealBreaker": a["dealBreaker"],
        "wouldBeSkipped": result["wouldBeSkipped"],
        "scoredAt": store._now(),
    })


def add(profile_id: str, data: ExampleCreate, client, model_id: str, *, get=ats.http_get, fetch=tryit.fetch_page_text) -> Example:
    req = TryRequest(url=data.url, text=data.text, company=data.company, title=data.title)
    job = tryit.find_job(req, get, fetch)
    job.company = job.company or data.company
    job.title = job.title or data.title
    eid = store.example_id(job.key)
    if store.get_example(profile_id, eid):
        raise tryit.TryError("That posting is already in your examples.")
    example = Example(
        exampleId=eid, company=job.company, title=job.title, url=job.url, location=job.location,
        workplace=job.workplace or "", yourScore=data.yourScore, pros=data.pros, cons=data.cons, note=data.note,
        text=job.description[:MAX_TEXT], createdAt=store._now(),
    )
    result = tryit.evaluate(profile_id, job, client, model_id)
    saved = _apply(example, result)
    store.put_example(profile_id, saved)
    return saved


def rescore(profile_id: str, example: Example, client, model_id: str) -> Example:
    job = Job(
        key=f"example:{example.exampleId}", company=example.company, title=example.title, url=example.url,
        ats="web", location=example.location, workplace=example.workplace, description=example.text, source="web",
    )
    saved = _apply(example, tryit.evaluate(profile_id, job, client, model_id))
    store.put_example(profile_id, saved)
    return saved
