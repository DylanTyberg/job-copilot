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
