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
from .models import Claim, Fact, Preferences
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
        (experience, project, skill, achievement, education, story) and tags. Returns the best matches first."""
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
        no cited fact contains. Call this before presenting any draft that describes the user's experience."""
        facts = {f.factId: f for f in store.list_facts(profile())}
        return check_claims(claims, facts)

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
