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


SMARTRECRUITERS_LIST = {
    "limit": 100, "offset": 0, "totalFound": 3,
    "content": [
        {"id": "743999000111", "name": " Software Engineer I ", "releasedDate": "2026-12-10T14:00:00.000Z",
         "company": {"identifier": "Acme1", "name": "Acme One"},
         "location": {"city": "New York", "region": "NY", "country": "us", "remote": False, "hybrid": True,
                      "fullLocation": "New York, NY, United States"}},
        {"id": "743999000222", "name": "Platform Engineer", "company": {"name": "Acme One"},
         "location": {"city": "Austin", "region": "TX", "country": "us", "remote": True}},
        {"id": "bad id!", "name": "Broken"},
    ],
}
SMARTRECRUITERS_DETAIL = {
    "jobAd": {"sections": {
        "companyDescription": {"title": "Company", "text": "<p>Ignored here.</p>"},
        "jobDescription": {"title": "Job Description", "text": "<p>Build <b>APIs</b> on AWS.</p><ul><li>Python</li></ul>"},
        "qualifications": {"title": "Qualifications", "text": "<p>BS in CS.</p>"},
    }}
}

WORKABLE = {
    "name": "Tiny Co",
    "jobs": [
        {"title": "Software Engineer", "shortcode": "AB12CD34EF", "shortlink": "https://apply.workable.com/j/AB12CD34EF",
         "url": "https://apply.workable.com/tinyco/j/AB12CD34EF/", "city": "New York", "state": "New York",
         "country": "United States", "telecommuting": False, "published_on": "2026-12-12",
         "description": "&lt;p&gt;Ship &lt;b&gt;features&lt;/b&gt;.&lt;/p&gt;"},
        {"title": "Remote Engineer", "shortcode": "ZZ99", "url": "https://apply.workable.com/tinyco/j/ZZ99/",
         "telecommuting": True, "locations": [{"city": "Denver", "region": "Colorado", "country": "United States", "hidden": False}],
         "description": "<p>Work anywhere.</p>"},
        {"title": "No link", "shortcode": "XX", "url": "javascript:alert(1)"},
        {"title": "No code", "url": "https://apply.workable.com/tinyco/j/"},
    ],
}


def test_smartrecruiters_pages_normalizes_and_reads_the_description_later():
    seen = []

    def get(url):
        seen.append(url)
        return SMARTRECRUITERS_DETAIL if "/postings/743999000111" in url else SMARTRECRUITERS_LIST

    jobs = ats.smartrecruiters("", "Acme1", get)
    assert [j.key for j in jobs] == ["smartrecruiters:Acme1:743999000111", "smartrecruiters:Acme1:743999000222"]
    first, second = jobs
    assert first.company == "Acme One" and first.title == "Software Engineer I"
    assert first.location == "New York, NY, United States" and first.workplace == "hybrid"
    assert first.url == "https://jobs.smartrecruiters.com/Acme1/743999000111" and first.posted_at.startswith("2026-12-10")
    assert second.location == "Austin, TX, US" and second.workplace == "remote"
    assert "limit=100&offset=0&country=us" in seen[0] and len(seen) == 1  # totalFound is 3, so one page
    ats.load_description(first, get)
    assert first.description.startswith("Job Description\nBuild APIs on AWS.")
    assert "Python" in first.description and first.description.endswith("Qualifications\nBS in CS.")
    assert "Ignored" not in first.description


def test_smartrecruiters_reads_more_pages_up_to_a_cap():
    calls = []

    def get(url):
        calls.append(url)
        offset = int(url.split("offset=")[1].split("&")[0])
        return {"totalFound": 9999, "content": [{"id": f"{100000 + offset + i}", "name": "Engineer"} for i in range(100)]}

    jobs = ats.smartrecruiters("Big", "Big", get)
    assert len(calls) == 4 and len(jobs) == 400  # SMARTRECRUITERS_MAX_POSTINGS


def test_workable_normalizes_descriptions_places_and_unsafe_links():
    calls = []
    jobs = ats.workable("", "tinyco", lambda url: calls.append(url) or WORKABLE)
    assert calls == ["https://apply.workable.com/api/v1/widget/accounts/tinyco?details=true"]
    assert [j.key for j in jobs] == ["workable:tinyco:AB12CD34EF", "workable:tinyco:ZZ99"]
    first, second = jobs
    assert first.company == "Tiny Co" and first.url == "https://apply.workable.com/j/AB12CD34EF"
    assert first.location == "New York, New York, United States" and first.workplace == ""
    assert first.description == "Ship features." and first.posted_at == "2026-12-12"
    assert second.workplace == "remote" and second.location == "Denver, Colorado, United States"


def test_fetch_company_supports_the_new_boards_and_checks_the_token():
    assert ats.fetch_company("Tiny", "workable", "tinyco", lambda url: WORKABLE)
    assert ats.fetch_company("Acme", "smartrecruiters", "Acme1", lambda url: SMARTRECRUITERS_LIST)
    with pytest.raises(ats.BoardError):
        ats.fetch_company("Bad", "workable", "../etc", lambda url: WORKABLE)
