"""Minimal Hunter client: Domain Search (https://hunter.io/api-documentation/v2#domain-search).

One call lists the people Hunter knows at a company, with business email addresses and a confidence score.
Hunter bills by credit, and its free plan is small, so the caller counts calls against a monthly cap.
"""
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

ENDPOINT = "https://api.hunter.io/v2/domain-search"

Getter = Callable[[str, dict], dict]


class HunterError(Exception):
    """The lookup failed. The message is shown to the user."""


class HunterQuota(HunterError):
    """The plan's limit was hit, so more calls this run would fail too."""


class HunterBadParams(HunterError):
    """Hunter rejected a parameter (400). The caller may retry with fewer filters."""


def _get(url: str, headers: dict) -> dict:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise HunterError("Hunter rejected the API key (check hunterApiKey in the secret)") from error
        if error.code == 429:
            raise HunterQuota("Hunter's monthly limit is reached (HTTP 429)") from error
        if error.code == 403:
            raise HunterError("Hunter refused the request (HTTP 403: rate limit, or this plan has no API access)") from error
        if error.code == 400:
            raise HunterBadParams("Hunter did not accept the search filters (HTTP 400)") from error
        raise HunterError(f"Hunter error (HTTP {error.code})") from error
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise HunterError(f"could not reach Hunter ({error})") from error


def domain_search(
    api_key: str,
    company: str,
    *,
    department: str = "",
    limit: int = 10,
    get: Getter = _get,
) -> dict:
    """Returns Hunter's `data` object: domain, organization, pattern and an `emails` list.

    Hunter accepts a company name in place of a domain. The free plan allows at most 10 results per call.
    """
    params = {"company": company[:120], "type": "personal", "limit": str(min(limit, 10))}
    if department:
        params["department"] = department
    url = f"{ENDPOINT}?{urllib.parse.urlencode(params)}"
    body = get(url, {"X-API-KEY": api_key, "Accept": "application/json"})
    data = body.get("data")
    return data if isinstance(data, dict) else {}
