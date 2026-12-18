import json

import pytest
from starlette.testclient import TestClient

from app import store
from app.mcp_server import create_app
from app.models import FactInput

KEY = "test-mcp-key"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture
def mcp_client():
    with TestClient(create_app(key_provider=lambda: KEY)) as client:
        yield client


def rpc(client, method, params=None, key=KEY, id_=1):
    headers = dict(HEADERS)
    if key is not None:
        headers["Authorization"] = f"Bearer {key}"
    body = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}
    return client.post("/mcp", headers=headers, content=json.dumps(body))


def call_tool(client, name, arguments):
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return result


def seed():
    return store.create_fact(
        "me",
        FactInput(
            type="achievement",
            title="Cut API latency",
            text="Reduced p95 latency of the checkout API by 40%.",
            tags=["aws"],
        ),
    )


def test_health_is_open(mcp_client):
    assert mcp_client.get("/health").json() == {"ok": True}


@pytest.mark.parametrize("key", [None, "wrong-key", ""])
def test_requests_without_the_right_key_are_rejected(mcp_client, key):
    assert rpc(mcp_client, "tools/list", key=key).status_code == 401


def test_empty_server_key_never_authorizes():
    with TestClient(create_app(key_provider=lambda: "")) as client:
        assert rpc(client, "tools/list", key="").status_code == 401


def test_only_read_only_tools_are_exposed(mcp_client):
    tools = rpc(mcp_client, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == {"search_facts", "get_fact", "list_facts", "get_preferences", "verify_claims"}
    assert all(t["annotations"]["readOnlyHint"] is True for t in tools)


def test_search_facts_returns_matches(mcp_client):
    fact = seed()
    result = call_tool(mcp_client, "search_facts", {"query": "latency"})
    text = json.dumps(result)
    assert fact.factId in text


def test_verify_claims_flags_invented_numbers(mcp_client):
    fact = seed()
    result = call_tool(
        mcp_client,
        "verify_claims",
        {
            "claims": [
                {"text": "Reduced latency by 40%.", "factIds": [fact.factId]},
                {"text": "Reduced latency by 90%.", "factIds": [fact.factId]},
            ]
        },
    )
    payload = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    assert payload["ok"] is False
    assert [r["status"] for r in payload["results"]] == ["supported", "unsupported"]
