from app.grounding import verify_claims
from app.models import Claim, Fact

LATENCY = Fact(
    factId="f_1",
    type="achievement",
    title="Cut API latency",
    text="Reduced p95 latency of the checkout API by 40%.",
    details="Took about 3 months.",
    org="Acme",
    startDate="2023-02",
    endDate="2023-06",
    tags=["aws"],
    createdAt="2026-01-01T00:00:00Z",
    updatedAt="2026-01-01T00:00:00Z",
)
FACTS = {"f_1": LATENCY}


def check(text, ids):
    return verify_claims([Claim(text=text, factIds=ids)], FACTS)


def test_supported_claim_passes():
    result = check("Reduced checkout API latency by 40%.", ["f_1"])
    assert result["ok"] is True
    assert result["results"][0]["status"] == "supported"


def test_claim_without_citation_fails():
    result = check("Led a team of engineers.", [])
    assert result["ok"] is False
    assert "cites no facts" in result["results"][0]["problems"]


def test_unknown_fact_id_fails():
    result = check("Reduced latency.", ["f_missing"])
    assert result["ok"] is False
    assert "unknown fact ids: f_missing" in result["results"][0]["problems"]


def test_invented_number_fails():
    result = check("Reduced checkout API latency by 60%.", ["f_1"])
    assert result["ok"] is False
    assert "60" in result["results"][0]["problems"][0]


def test_numbers_from_dates_and_details_are_allowed():
    assert check("Worked on this in 2023 for 3 months.", ["f_1"])["ok"] is True


def test_every_claim_is_reported_and_one_failure_fails_the_draft():
    claims = [
        Claim(text="Reduced latency by 40%.", factIds=["f_1"]),
        Claim(text="Managed 12 engineers.", factIds=["f_1"]),
    ]
    result = verify_claims(claims, FACTS)
    assert result["ok"] is False
    assert [r["status"] for r in result["results"]] == ["supported", "unsupported"]


def test_comma_formatted_numbers_match():
    fact = LATENCY.model_copy(update={"text": "Handled 1,200 requests per second."})
    claim = Claim(text="Handled 1200 requests per second.", factIds=["f_1"])
    assert verify_claims([claim], {"f_1": fact})["ok"] is True
