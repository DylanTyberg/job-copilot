from email.message import EmailMessage

import pytest

from app import store
from app.models import FactInput, Preferences, WatchCompany
from jobs import alerts, mailproc, scout

from .test_scout import FakeBedrock, fake_get

TRACK = "?trackingId=AAAA&refId=BBBB&lipi=CCCC&midToken=SECRET1&midSig=SECRET2&trk=x&trkEmail=y&eid=z&otpToken=SIGNINTOKEN"

LINKEDIN_TEXT = f"""Hi Pat,
Acme Robotics is hiring for a Platform Engineer role. This is based on your alert for "devops".

Manage alerts: https://www.linkedin.com/comm/jobs/alerts?otpToken=SIGNINTOKEN
Platform Engineer
Acme Robotics
New York, NY
Apply with resume & profile
View job: https://www.linkedin.com/comm/jobs/view/4500000001/{TRACK}

---------------------------------------------------------

Site Reliability Engineer
Globex
Bethpage, NY

This company is actively hiring
View job: https://www.linkedin.com/comm/jobs/view/4500000002/{TRACK}

---------------------------------------------------------

See all jobs on LinkedIn:  https://www.linkedin.com/comm/jobs/search-results/?keywords=x

New jobs from your other alerts

<strong class="font-bold" style="font-weight: 600;">software engineer</strong> jobs in Washington DC-Baltimore Area

Software Engineer 1
Initech
Washington DC-Baltimore Area
$110K-$130K / year
View job: https://www.linkedin.com/comm/jobs/view/4500000003/{TRACK}

---------------------------------------------------------

Software Engineer
Hooli
New York, NY

16 school alumni
View job: https://www.linkedin.com/comm/jobs/view/4500000004/{TRACK}

---------------------------------------------------------

Stand out and let hirers know when a role they've posted is your top choice.
https://www.linkedin.com/comm/premium/products/?otpToken=SIGNINTOKEN
"""


def card(company, title, pct, tags, href_id, posted="1 hour ago"):
    link = f"https://jobright.ai/jobs/info/{href_id}?utm_source=ABCD&amp;imp_id=XYZXYZ&amp;utm_medium=email"
    tag_html = "".join(f'<p id="job-tag" style="x">{t}</p>' for t in tags)
    return (
        f'<a href="{link}"><table id="job-section"><tr><td><table id="job-container"><tr><td>'
        f'<p id="job-company-name">{company}</p><p id="job-company-categories"><!-- -->Finance<!-- --> · Late Stage<!-- --></p>'
        f'<p id="job-match-percentage"><span>{pct}<!-- -->%</span></p>'
        f'<p id="job-title"><a href="{link}">{title}</a></p>{tag_html}'
        f'<span id="job-time-posted">{posted}<!-- --> ·<!-- --> </span></td></tr></table></td></tr></table></a>'
    )


JOBRIGHT_HTML = (
    "<html><body><span>preheader</span>"
    + card("Initrode", "Full Stack AI Engineer - May 2027 Grads", 88, ["$150K/yr - $255K/yr", "New York, NY", "3+ referrals"], "66f0aa11bb22cc33dd44ee55")
    + '<p id="more-great-matches-text">More Great Matches</p>'
    + card("Umbrella Labs", "Forward Deployed AI Engineer", 80, ["$120K/yr - $120K/yr", "Remote", "5+ referrals"], "66f0aa11bb22cc33dd44ee66")
    + '<a href="https://jobright.ai/jobs/recommend?utm_source=x">View More</a>'
    + '<a href="https://us-west-2.user-subscription.com/uw/abc">Unsubscribe</a></body></html>'
)


# ------------------------------------------------------------------- parsing

def test_linkedin_roles_are_read_from_the_plain_text():
    jobs = alerts.parse_linkedin(LINKEDIN_TEXT)
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Platform Engineer", "Acme Robotics", "New York, NY"),
        ("Site Reliability Engineer", "Globex", "Bethpage, NY"),
        ("Software Engineer 1", "Initech", "Washington DC-Baltimore Area"),
        ("Software Engineer", "Hooli", "New York, NY"),
    ]
    assert jobs[2].salary == "$110K-$130K / year"
    assert jobs[0].key == "linkedin:4500000001" and jobs[0].source == "linkedin"


def test_links_are_rebuilt_from_the_job_id_so_no_tokens_are_kept():
    dumped = " ".join(j.model_dump_json() for j in alerts.parse_linkedin(LINKEDIN_TEXT) + alerts.parse_jobright(JOBRIGHT_HTML))
    for secret in ("SECRET1", "SECRET2", "SIGNINTOKEN", "trackingId", "utm_source", "imp_id"):
        assert secret not in dumped
    assert alerts.parse_linkedin(LINKEDIN_TEXT)[0].url == "https://www.linkedin.com/jobs/view/4500000001/"
    assert alerts.parse_jobright(JOBRIGHT_HTML)[0].url == "https://jobright.ai/jobs/info/66f0aa11bb22cc33dd44ee55"


def test_jobright_cards_are_read_by_their_element_ids():
    jobs = alerts.parse_jobright(JOBRIGHT_HTML)
    assert [(j.title, j.company, j.location, j.salary, j.matchPct) for j in jobs] == [
        ("Full Stack AI Engineer - May 2027 Grads", "Initrode", "New York, NY", "$150K/yr - $255K/yr", 88),
        ("Forward Deployed AI Engineer", "Umbrella Labs", "Remote", "$120K/yr - $120K/yr", 80),
    ]
    assert jobs[0].key == "jobright:66f0aa11bb22cc33dd44ee55"


def test_links_to_other_sites_are_not_accepted():
    html = card("Evil", "Engineer", 90, ["New York, NY"], "x").replace("https://jobright.ai", "https://evil.example")
    assert alerts.parse_jobright(f"<html>{html}</html>") == []
    text = "Engineer\nEvil\nNew York, NY\nView job: https://evil.example/comm/jobs/view/4500000009/"
    assert alerts.parse_linkedin(text) == []


def test_only_alert_senders_are_recognised():
    assert alerts.sender_kind("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>") == "linkedin"
    assert alerts.sender_kind("Jobright <noreply@jobright.ai>") == "jobright"
    assert alerts.sender_kind("Someone <jobs@linkedin.com.evil.example>") is None
    assert alerts.sender_kind("Recruiter <jobs@acme.example>") is None
    assert alerts.sender_kind("LinkedIn <messages-noreply@linkedin.com>") is None


# ------------------------------------------------------------ mail processing

def alert_email(sender, subject, plain=None, html=None):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "me@gmail.example"
    msg["Subject"] = subject
    msg.set_content(plain or "fallback")
    if html:
        msg.add_alternative(html, subtype="html")
    return msg.as_bytes()


class NoModel:
    def converse(self, **kw):
        raise AssertionError("alert emails must not call the model")


def test_alert_emails_save_their_roles_without_calling_the_model(monkeypatch):
    raw = alert_email("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "Acme is hiring", plain=LINKEDIN_TEXT)
    item = mailproc.process("me", "k1", raw, client=NoModel(), model_id="m")
    assert item.status == "ignored" and "4 roles" in item.summary
    assert {a.key for a in store.list_alert_jobs("me")} == {f"linkedin:450000000{i}" for i in (1, 2, 3, 4)}
    assert all(a.receivedAt for a in store.list_alert_jobs("me"))
    assert mailproc.process("me", "k1", raw, client=NoModel(), model_id="m") is None            # same email twice
    again = mailproc.process("me", "k2", raw, client=NoModel(), model_id="m")                     # same roles in a new email
    assert "0 new" in again.summary and len(store.list_alert_jobs("me")) == 4


def test_jobright_cards_with_odd_tags_and_a_placeholder_id():
    """The shapes seen in real emails: no salary tag, "From $80K/yr", a weekly rate, a fresh "15 minutes ago", and a link whose
    id the sanitizer replaced (those cannot be rebuilt into a safe link, so they are left out rather than guessed)."""
    html = (
        "<html><body>"
        + card("Dev10", "Entry Level Data Engineer", 73, ["$600/wk - $600/wk", "New York, NY", "1+ referrals"], "66f0aa11bb22cc33dd440008")
        + card("Veeva Systems", "Associate Technical Consultant - Entry-Level Consulting", 72, ["From $80K/yr", "New York, NY", "10+ referrals"], "66f0aa11bb22cc33dd440004")
        + card("ATC", "Data Analyst", 50, ["New York, NY"], "66f0aa11bb22cc33dd440006", posted="15 minutes ago")
        + card("Ryan", "Full Stack AI Engineer", 88, ["$150K/yr - $255K/yr", "New York, NY"], "<token>")
        + "</body></html>"
    )
    jobs = alerts.parse_jobright(html)
    assert [j.company for j in jobs] == ["Dev10", "Veeva Systems", "ATC"]
    assert [j.location for j in jobs] == ["New York, NY"] * 3
    assert jobs[0].salary == "$600/wk - $600/wk" and jobs[1].salary == "From $80K/yr" and jobs[2].salary == ""
    assert [j.matchPct for j in jobs] == [73, 72, 50]
    assert all(j.url == f"https://jobright.ai/jobs/info/{j.key.split(':')[1]}" for j in jobs)
    assert not any("utm_" in j.url or "imp_id" in j.url for j in jobs)


def test_jobright_alerts_and_unreadable_alerts(monkeypatch):
    raw = alert_email("Jobright <noreply@jobright.ai>", "Initrode just posted a role", html=JOBRIGHT_HTML)
    assert "2 roles" in mailproc.process("me", "j1", raw, client=NoModel(), model_id="m").summary
    odd = alert_email("Jobright <noreply@jobright.ai>", "Something else", html="<p>Hello</p>")
    assert "no roles could be read" in mailproc.process("me", "j2", odd, client=NoModel(), model_id="m").summary


def test_old_alert_roles_are_pruned(monkeypatch):
    from app.models import AlertJob

    store.put_alert_jobs("me", [
        AlertJob(key="linkedin:4500000001", source="linkedin", company="A", title="T", url="https://www.linkedin.com/jobs/view/4500000001/", receivedAt="2020-01-01T00:00:00Z"),
        AlertJob(key="linkedin:4500000002", source="linkedin", company="B", title="T", url="https://www.linkedin.com/jobs/view/4500000002/", receivedAt=store._now()),
    ])
    assert store.prune_alert_jobs("me") == 1
    assert [a.key for a in store.list_alert_jobs("me")] == ["linkedin:4500000002"]


# ----------------------------------------------------------------- the scan

@pytest.fixture
def seeded():
    fact = store.create_fact("me", FactInput(type="project", title="Serverless apps", text="Built serverless AWS apps."))
    store.put_preferences("me", Preferences(
        targetRoles=["Software Engineer", "Platform Engineer"], locations=["New York, NY"], avoidTitleWords=["senior"],
        watchlist=[WatchCompany(name="Acme", ats="greenhouse", boardToken="acme")],
    ))
    return fact


def run(seeded, bedrock=None):
    bedrock = bedrock or FakeBedrock(seeded.factId)
    return scout.run("me", get=fake_get, client=bedrock, model_id="m", search_key=lambda: ""), bedrock


def queue_alerts():
    mailproc.process("me", "a1", alert_email("Jobright <noreply@jobright.ai>", "x", html=JOBRIGHT_HTML), client=NoModel(), model_id="m")
    mailproc.process("me", "a2", alert_email("LinkedIn <jobalerts-noreply@linkedin.com>", "x", plain=LINKEDIN_TEXT), client=NoModel(), model_id="m")


def test_alert_roles_are_filtered_scored_saved_and_cleared(seeded):
    queue_alerts()
    status, bedrock = run(seeded)
    postings = {p.postingKey: p for p in store.list_postings("me")}
    # Kept: Initrode (NY, title matches), Platform Engineer at Acme Robotics, Hooli. Dropped: remote, Bethpage and DC roles.
    assert {"jobright:66f0aa11bb22cc33dd44ee55", "linkedin:4500000001", "linkedin:4500000004"} <= set(postings)
    assert not {"jobright:66f0aa11bb22cc33dd44ee66", "linkedin:4500000002", "linkedin:4500000003"} & set(postings)
    top = postings["linkedin:4500000001"]
    assert top.source == "alert" and top.ats == "alert" and top.url == "https://www.linkedin.com/jobs/view/4500000001/"
    assert any("job-alert email" in p for p in bedrock.prompts)                                  # the model is told what it is missing
    assert store.list_alert_jobs("me") == []                                                    # all handled
    assert status.funnel["alerts"] == 6 and status.funnel["alerts_dropped"] == 3 and status.funnel["alerts_new"] == 3


def test_an_alert_role_on_a_board_you_scan_is_left_to_the_board(seeded):
    # fake_get's Acme board lists "Software Engineer" in New York, which the Hooli-style alert below duplicates for Acme.
    from app.models import AlertJob

    store.put_alert_jobs("me", [AlertJob(key="linkedin:4500000077", source="linkedin", company="Acme", title="Software Engineer",
                                         location="New York, NY", url="https://www.linkedin.com/jobs/view/4500000077/", receivedAt=store._now())])
    status, _ = run(seeded)
    assert status.funnel["alerts_on_boards"] == 1
    assert "linkedin:4500000077" not in {p.postingKey for p in store.list_postings("me")}
    assert store.list_alert_jobs("me") == []


def test_the_same_role_from_two_alerts_is_scored_once(seeded):
    from app.models import AlertJob

    mk = lambda key, src: AlertJob(key=key, source=src, company="Hooli Inc.", title="Software Engineer", location="New York, NY",
                                   url=f"https://www.linkedin.com/jobs/view/{key.split(':')[1]}/", receivedAt=store._now())
    store.put_alert_jobs("me", [mk("linkedin:4500000010", "linkedin"), mk("jobright:66f0aa11bb22cc33dd44ee99", "jobright")])
    status, bedrock = run(seeded)
    assert status.funnel["alerts_new"] == 1
    assert len([p for p in store.list_postings("me") if p.company.startswith("Hooli")]) == 1


def test_a_role_that_was_not_scored_this_scan_waits_for_the_next(seeded, monkeypatch):
    monkeypatch.setattr(scout, "MAX_SCORED_PER_RUN", 0)
    queue_alerts()
    run(seeded)
    assert len(store.list_alert_jobs("me")) == 3
