import pytest

from app.models import Fact, Preferences
from jobs import scoring
from jobs.ats import Job

FACT = Fact(
    factId="f_bedrock", type="project", title="Bedrock investment agent",
    text="Built an LLM-powered investment agent on Amazon Bedrock for 4,000+ stocks.",
    createdAt="2026-01-01T00:00:00Z", updatedAt="2026-01-01T00:00:00Z",
)
JOB = Job(key="k", company="Acme", title="AI Engineer", url="https://x.test/1", ats="lever",
          location="Remote", description="Build agents on AWS.")


class FakeBedrock:
    def __init__(self, tool_input=None, content=None):
        self.calls = []
        self.tool_input = tool_input
        self.content = content

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        content = self.content
        if content is None:
            content = [{"toolUse": {"name": scoring.TOOL_NAME, "input": self.tool_input}}]
        return {"output": {"message": {"role": "assistant", "content": content}}}


def answer(reasons):
    return {"score": 88, "summary": "Strong fit.", "reasons": reasons, "concerns": ["Needs 3 yrs"], "dealBreaker": False}


def test_prompt_contains_facts_prefs_and_posting():
    prompt = scoring.build_prompt(JOB, Preferences(targetRoles=["AI Engineer"], dealBreakers=["clearance"]), [FACT])
    assert "[f_bedrock]" in prompt and "AI Engineer" in prompt and "clearance" in prompt
    assert "Build agents on AWS." in prompt


def test_forces_the_tool_and_returns_assessment():
    client = FakeBedrock(answer([{"text": "Built a Bedrock agent covering 4,000+ stocks.", "factIds": ["f_bedrock"]}]))
    scored = scoring.score_job(client, "model-x", JOB, Preferences(), [FACT])
    call = client.calls[0]
    assert call["modelId"] == "model-x"
    assert call["toolConfig"]["toolChoice"] == {"tool": {"name": scoring.TOOL_NAME}}
    assert scored.assessment.score == 88
    assert [r.factIds for r in scored.assessment.reasons] == [["f_bedrock"]]
    assert scored.dropped_reasons == 0


def test_ungrounded_reasons_are_dropped():
    client = FakeBedrock(answer([
        {"text": "Built a Bedrock agent.", "factIds": ["f_bedrock"]},
        {"text": "Led a team of 12 engineers.", "factIds": ["f_bedrock"]},   # 12 not in the fact
        {"text": "Knows Kubernetes.", "factIds": ["f_nope"]},                # unknown fact
        {"text": "Great communicator.", "factIds": []},                      # cites nothing
    ]))
    scored = scoring.score_job(client, "m", JOB, Preferences(), [FACT])
    assert [r.text for r in scored.assessment.reasons] == ["Built a Bedrock agent."]
    assert scored.dropped_reasons == 3
    assert scored.assessment.score == 88


def test_missing_tool_call_raises():
    with pytest.raises(ValueError, match="did not return"):
        scoring.score_job(FakeBedrock(content=[{"text": "sorry"}]), "m", JOB, Preferences(), [FACT])


def test_invalid_score_raises():
    bad = answer([])
    bad["score"] = 140
    with pytest.raises(ValueError, match="unusable"):
        scoring.score_job(FakeBedrock(bad), "m", JOB, Preferences(), [FACT])


def test_empty_fact_bank_is_called_out_in_prompt():
    assert "fact bank is empty" in scoring.build_prompt(JOB, Preferences(), [])


# ------------------------------------------------- compact prompts and usage

def many_facts(n=30):
    facts = [FACT]
    for i in range(n):
        facts.append(Fact(factId=f"f_{i}", type="skill", title=f"Unrelated skill number {i}", tags=[f"tag{i}"],
                          text="Something else entirely.", createdAt="2026-01-01T00:00:00Z", updatedAt="2026-01-01T00:00:00Z"))
    return facts


def test_only_relevant_facts_are_shown_not_the_whole_bank():
    bank = many_facts(40)
    bank[0] = FACT.model_copy(update={"tags": ["bedrock", "aws"]})
    client = FakeBedrock(answer([{"text": "Built an investment agent.", "factIds": ["f_bedrock"]}]))
    scored = scoring.score_job(client, "m", JOB, Preferences(), bank)
    prompt = client.calls[0]["messages"][0]["content"][0]["text"]
    assert "f_bedrock" in prompt and "Unrelated skill number 39" not in prompt
    assert 'shown="6 of 41"' in prompt and len(scored.shown) == 6
    assert scored.shown[0].factId == "f_bedrock"


def test_reasons_citing_facts_the_model_was_not_shown_are_dropped():
    bank = many_facts(40)
    client = FakeBedrock(answer([
        {"text": "Built an investment agent.", "factIds": ["f_bedrock"]},
        {"text": "Knows an unrelated skill.", "factIds": ["f_39"]},    # exists, but was not shown
    ]))
    scored = scoring.score_job(client, "m", JOB, Preferences(), bank)
    assert [r.factIds for r in scored.assessment.reasons] == [["f_bedrock"]] and scored.dropped_reasons == 1


def test_the_prompt_carries_the_profile_and_keywords_and_a_shorter_output_budget():
    prefs = Preferences(profile="New grad, serverless AWS.", mustHave=["python"], niceToHave=["docker"])
    client = FakeBedrock(answer([]))
    scoring.score_job(client, "m", JOB, prefs, [FACT])
    prompt = client.calls[0]["messages"][0]["content"][0]["text"]
    assert "<profile>\nNew grad, serverless AWS.\n</profile>" in prompt
    assert "Must-have technologies: python" in prompt and "Nice-to-have technologies: docker" in prompt
    assert client.calls[0]["inferenceConfig"]["maxTokens"] == 900
    assert "<profile>" not in scoring.build_prompt(JOB, Preferences(), [FACT])


def test_the_system_prompt_warns_that_only_some_facts_are_shown():
    assert "only the facts most relevant" in scoring.SYSTEM and "under 25 words" in scoring.SYSTEM


def test_descriptions_are_trimmed_of_boilerplate_and_capped():
    body = "Real duties. " * 150          # about 1,950 characters
    text = body + "Acme is an equal opportunity employer. " + "Benefits and perks. " * 300
    trimmed = scoring.trim_description(text)
    assert trimmed.startswith("Real duties.") and "equal opportunity" not in trimmed and len(trimmed) < 2100
    assert len(scoring.trim_description("x" * 20000)) == 4000
    assert scoring.trim_description("A short posting. We are an equal opportunity employer.") == \
        "A short posting. We are an equal opportunity employer."     # too early in the text to treat as a tail
    assert scoring.trim_description("") == ""


def test_usage_is_returned_with_the_result_and_with_errors():
    class WithUsage(FakeBedrock):
        def converse(self, **kwargs):
            out = super().converse(**kwargs)
            out["usage"] = {"inputTokens": 100, "outputTokens": 20}
            return out

    ok = scoring.score_job(WithUsage(answer([])), "m", JOB, Preferences(), [FACT])
    assert ok.usage == {"inputTokens": 100, "outputTokens": 20}
    with pytest.raises(scoring.ModelCallError) as caught:
        scoring.score_job(WithUsage(content=[{"text": "sorry"}]), "m", JOB, Preferences(), [FACT])
    assert caught.value.usage == {"inputTokens": 100, "outputTokens": 20}


def _want(factor_id="w_mentor", type_="goal", title="Be mentored by seniors", text="I want a team where senior engineers mentor me."):
    return Fact(factId=factor_id, type=type_, title=title, text=text, createdAt="2026-01-01T00:00:00Z", updatedAt="2026-02-01T00:00:00Z")


def test_goals_and_preferences_are_always_shown_even_when_nothing_in_the_posting_matches_them():
    bank = [*many_facts(40), _want(), _want("w_small", "preference", "Small team", "I like teams under 30 people.")]
    client = FakeBedrock(answer([{"text": "Matches your goal of being mentored.", "factIds": ["w_mentor"]}]))
    scored = scoring.score_job(client, "m", JOB, Preferences(), bank)
    prompt = client.calls[0]["messages"][0]["content"][0]["text"]
    assert "<candidate_wants>" in prompt and "[w_mentor] goal: Be mentored by seniors" in prompt and "[w_small] preference" in prompt
    assert "candidate_wants" in scoring.SYSTEM and "never treat a want as evidence" in scoring.SYSTEM
    assert [r.factIds for r in scored.assessment.reasons] == [["w_mentor"]]          # citing a want is fine
    assert {"w_mentor", "w_small"} <= {f.factId for f in scored.shown}


def test_wants_do_not_count_toward_the_bank_size_or_the_relevant_facts():
    bank = [*many_facts(40), *[_want(f"w_{i}", "interest", f"Topic {i}", "Developer tools.") for i in range(3)]]
    client = FakeBedrock(answer([]))
    scoring.score_job(client, "m", JOB, Preferences(), bank)
    prompt = client.calls[0]["messages"][0]["content"][0]["text"]
    assert 'shown="6 of 41"' in prompt                                                # 41 things done, not 44


def test_no_wants_means_no_wants_block():
    client = FakeBedrock(answer([]))
    scoring.score_job(client, "m", JOB, Preferences(), [FACT])
    assert "candidate_wants" not in client.calls[0]["messages"][0]["content"][0]["text"].replace("candidate_wants block", "")


def test_a_want_can_not_be_picked_as_evidence():
    from jobs import retrieval

    bank = [FACT, _want()]
    assert [f.factId for f in retrieval.select_facts("Mentor", "mentored by seniors", bank)] == ["f_bedrock"]
    assert [f.factId for f in retrieval.wants(bank)] == ["w_mentor"]
    assert [f.factId for f in retrieval.evidence(bank)] == ["f_bedrock"]
