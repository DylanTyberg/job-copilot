import pytest

from jobs import ats

GREENHOUSE_LIST = {
    "jobs": [
        {
            "id": 8172508,
            "title": "Software Engineer, Payments",
            "absolute_url": "https://stripe.com/jobs/search?gh_jid=8172508",
            "location": {"name": "Remote - US"},
            "first_published": "2026-09-03T13:32:53-04:00",
            "updated_at": "2026-10-07T19:02:27-04:00",
        },
        {"id": 2, "title": "No link", "absolute_url": "javascript:alert(1)", "location": {"name": "NYC"}},
    ]
}

LEVER = [
    {
        "id": "6ed76ce8-4156-4b60-b120-403538bd66cd",
        "text": "Forward Deployed Engineer",
        "hostedUrl": "https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd",
        "categories": {"location": "New York, NY", "team": "Engineering"},
        "workplaceType": "hybrid",
        "createdAt": 1786469891368,
        "descriptionPlain": "Build software.",
    }
]

ASHBY = {
    "jobs": [
        {
            "id": "34413f8d",
            "title": " Software Engineer, Cloud",
            "location": "New York, NY (HQ)",
            "isListed": True,
            "isRemote": True,
            "workplaceType": "Hybrid",
            "jobUrl": "https://jobs.ashbyhq.com/ramp/34413f8d",
            "publishedAt": "2026-04-07T17:12:35.753+00:00",
            "descriptionPlain": "ABOUT RAMP",
            "compensation": {"scrapeableCompensationSalarySummary": "$211.4K - $290.6K"},
        },
        {"id": "hidden", "title": "Unlisted", "isListed": False, "jobUrl": "https://jobs.ashbyhq.com/ramp/hidden"},
    ]
}


def test_greenhouse_normalizes_and_skips_unsafe_urls():
    jobs = ats.greenhouse("Stripe", "stripe", lambda url: GREENHOUSE_LIST)
    assert len(jobs) == 1
    job = jobs[0]
    assert job.key == "greenhouse:stripe:8172508"
    assert job.workplace == "remote"
    assert job.posted_at.startswith("2026-09-03")
    assert job.description == "" and job.detail_url.endswith("/boards/stripe/jobs/8172508")


def test_greenhouse_description_is_unescaped_and_flattened():
    job = ats.greenhouse("Stripe", "stripe", lambda url: GREENHOUSE_LIST)[0]
    detail = {"content": "&lt;h2&gt;Who we are&lt;/h2&gt;&lt;p&gt;We build &amp;amp; ship.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;"}
    ats.load_description(job, lambda url: detail)
    assert job.description == "Who we are\n\nWe build & ship.\n\nPython"


def test_lever_uses_workplace_type_and_converts_timestamp():
    job = ats.lever("Palantir", "palantir", lambda url: LEVER)[0]
    assert job.key == "lever:palantir:6ed76ce8-4156-4b60-b120-403538bd66cd"
    assert job.workplace == "hybrid"
    assert job.posted_at.startswith("2026-")
    assert job.description == "Build software."


def test_ashby_prefers_workplace_type_over_is_remote_and_skips_unlisted():
    jobs = ats.ashby("Ramp", "ramp", lambda url: ASHBY)
    assert len(jobs) == 1
    assert jobs[0].title == "Software Engineer, Cloud"
    assert jobs[0].workplace == "hybrid"
    assert jobs[0].salary == "$211.4K - $290.6K"


def test_fetch_company_validates_input():
    with pytest.raises(ats.BoardError, match="not supported"):
        ats.fetch_company("X", "workday", "x")
    with pytest.raises(ats.BoardError, match="token"):
        ats.fetch_company("X", "greenhouse", "../etc/passwd")


def test_descriptions_are_clipped():
    big = [{**LEVER[0], "descriptionPlain": "x" * 50_000}]
    assert len(ats.lever("P", "p", lambda url: big)[0].description) == ats.MAX_DESCRIPTION_CHARS
