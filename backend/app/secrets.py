"""Reads values from the app's Secrets Manager secret, cached briefly so rotation takes effect."""
import json
import time

import boto3

from .config import settings

_TTL_SECONDS = 300
_cache: dict = {"values": {}, "at": 0.0}


def get_secret(name: str) -> str:
    """One field of the JSON secret. Returns "" when the field is missing or empty."""
    now = time.time()
    if not _cache["values"] or now - _cache["at"] >= _TTL_SECONDS:
        response = boto3.client("secretsmanager").get_secret_value(SecretId=settings().secret_arn)
        _cache.update(values=json.loads(response["SecretString"]), at=now)
    return _cache["values"].get(name, "") or ""


def get_mcp_key() -> str:
    return get_secret("mcpApiKey")
