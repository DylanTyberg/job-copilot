"""Read-only MCP server over the fact bank. CloudFront sends /mcp here.

Agents and Claude can look facts up and check drafts against them. They cannot create,
change or delete facts: the fact bank is written only through the web app.
"""
import hmac
from typing import Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import store
from .config import settings
from .grounding import verify_claims as check_claims
from .models import WANT_TYPES, Claim, Fact, Preferences
from .secrets import get_mcp_key

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


class BearerKeyAuth:
    """Requires `Authorization: Bearer <key>` on every request except /health."""

    def __init__(self, app, key_provider: Callable[[], str]):
        self.app = app
        self.key_provider = key_provider

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/health":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        header = headers.get(b"authorization", b"").decode()
        provided = header[7:].strip() if header.lower().startswith("bearer ") else ""
        expected = self.key_provider()
        if not expected or not provided or not hmac.compare_digest(provided.encode(), expected.encode()):
            response = JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_server() -> MCPServer:
    mcp = MCPServer(
        name="job-copilot",
        instructions=(
            "Read-only access to the user's fact bank and job-search preferences. "
            "Use search_facts to find evidence before writing anything about the user's experience. "
            "Only state things that a fact supports, and call verify_claims on any draft before presenting it."
        ),
    )

    def profile() -> str:
        return settings().default_profile

    @mcp.tool(annotations=READ_ONLY)
    def search_facts(query: str, type: str | None = None, tags: list[str] | None = None, limit: int = 10) -> list[Fact]:
        """Search the user's verified facts by keyword. Optionally filter by type
        (experience, project, skill, achievement, education, story, goal, preference, interest) and tags. Returns the
        best matches first. Goals, preferences and interests are what the user wants, not things they have done."""
        return store.search_facts(profile(), query, type=type, tags=tags, limit=limit)

    @mcp.tool(annotations=READ_ONLY)
    def get_fact(fact_id: str) -> Fact | None:
        """Get one fact by id, including its details. Returns null if it does not exist."""
        return store.get_fact(profile(), fact_id)

    @mcp.tool(annotations=READ_ONLY)
    def list_facts(type: str | None = None) -> list[dict]:
        """List every fact as a short summary (id, type, title, org, dates, tags). Use get_fact for the full text."""
        return [
            {
                "factId": f.factId,
                "type": f.type,
                "title": f.title,
                "org": f.org,
                "startDate": f.startDate,
                "endDate": f.endDate,
                "tags": f.tags,
            }
            for f in store.list_facts(profile())
            if type is None or f.type == type
        ]

    @mcp.tool(annotations=READ_ONLY)
    def get_preferences() -> Preferences:
        """Get the user's job-search preferences: target roles, locations, remote preference,
        minimum salary, deal breakers and the company watchlist."""
        return store.get_preferences(profile())

    @mcp.tool(annotations=READ_ONLY)
    def verify_claims(claims: list[Claim]) -> dict:
        """Check a draft against the fact bank. Each claim lists the fact ids that support it.
        A claim fails if it cites no facts, cites an unknown fact, or contains a number that
        no cited fact contains. Facts of type goal, preference or interest do not count as support. Call this
        before presenting any draft that describes the user's experience."""
        # Goals, preferences and interests are wishes, not experience, so they cannot support a claim.
        facts = {f.factId: f for f in store.list_facts(profile()) if f.type not in WANT_TYPES}
        return check_claims(claims, facts)

    @mcp.tool(annotations=READ_ONLY)
    def get_company_brief(company: str) -> dict | None:
        """Get the saved prep brief for a company: summary, product, news, engineering, interview process,
        why the user fits, gaps, likely questions and sources. Returns null if no brief exists yet
        (the user creates briefs in the web app)."""
        found = store.get_brief(profile(), store.brief_id(company))
        # A failed re-run keeps the earlier content, so "has content" is the right test, not the status.
        return found.model_dump() if found and (found.summary or found.whyYouFit or found.product) else None

    @mcp.tool(annotations=READ_ONLY)
    def list_outreach_drafts(company: str = "", include_handled: bool = False) -> list[dict]:
        """List the outreach drafts the app prepared for high-scoring roles: the role, who to contact (name,
        title, business email if known), and the drafted email and LinkedIn note. Nothing here has been sent.
        Filter by company name; by default only drafts the user has not yet marked contacted or skipped."""
        wanted = store.brief_id(company) if company.strip() else ""
        out = []
        for record in store.list_outreach(profile()):
            if record.status != "ready" or (record.handled != "new" and not include_handled):
                continue
            if wanted and store.brief_id(record.company) != wanted:
                continue
            out.append(record.model_dump(include={"company", "title", "url", "score", "handled", "contacts", "drafts", "finishedAt"}))
        return out[:25]

    return mcp


def create_app(key_provider: Callable[[], str] = get_mcp_key):
    mcp = build_server()
    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Behind CloudFront the Host header is the Lambda URL, not localhost. Requests are
        # authenticated with a bearer key, so DNS rebinding protection adds nothing here.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    app.add_route("/health", health)
    app.add_middleware(BearerKeyAuth, key_provider=key_provider)
    return app


app = create_app()
