"""Minimal Tavily Search client (https://docs.tavily.com/documentation/api-reference/endpoint/search)."""
import json
import urllib.error
import urllib.request
from typing import Callable

ENDPOINT = "https://api.tavily.com/search"

Poster = Callable[[str, dict, dict], dict]


class SearchError(Exception):
    """The search failed. The message is shown to the user."""


class SearchQuotaExceeded(SearchError):
    """The key's plan limit was hit, so more searches this run would fail too."""


def _post(url: str, headers: dict, body: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise SearchError("Tavily rejected the API key (check searchApiKey in the secret)") from error
        if error.code in (429, 432, 433):
            raise SearchQuotaExceeded(f"Tavily limit reached (HTTP {error.code})") from error
        raise SearchError(f"Tavily error (HTTP {error.code})") from error
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise SearchError(f"could not reach Tavily ({error})") from error


def search(
    api_key: str,
    query: str,
    include_domains: list[str] | None = None,
    *,
    raw_content: bool = False,
    max_results: int = 20,
    topic: str = "general",
    days: int | None = None,
    post: Poster = _post,
) -> list[dict]:
    """Returns result dicts with title, url, content and (optionally) raw_content. One basic search is 1 credit."""
    body: dict = {
        "query": query[:400],
        "search_depth": "basic",
        "max_results": max_results,
    }
    if include_domains:
        body["include_domains"] = include_domains
    if topic != "general":
        body["topic"] = topic
        if topic == "news" and days:
            body["days"] = days
    if raw_content:
        body["include_raw_content"] = "text"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    return list(post(ENDPOINT, headers, body).get("results", []))
