"""Tracks what the model costs, so a monthly dollar limit can be enforced.

Bedrock reports token usage on every call. Cost is tokens times the per-million price, which you set in
cdk.json (the defaults are Sonnet 4.6's list prices). Money is stored as whole micro-dollars (1 = $0.000001).
All three agents add to the same monthly counter. Only the scout stops at the limit.
"""
import os
from datetime import datetime, timezone

from . import store

MICROS = 1_000_000


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def classifier_prices() -> tuple[float, float]:
    """Per-million-token prices of the entry-level classifier model. They default to the scoring model's prices."""
    return (
        _env_float("CLASSIFIER_USD_PER_MTOK_IN", _env_float("MODEL_USD_PER_MTOK_IN", 3.0)),
        _env_float("CLASSIFIER_USD_PER_MTOK_OUT", _env_float("MODEL_USD_PER_MTOK_OUT", 15.0)),
    )


def cost_micros(usage: dict | None, prices: tuple[float, float] | None = None) -> int:
    """Cost of one call from Bedrock's `usage` block. Missing usage costs nothing (and is logged by the caller).
    `prices` is (input, output) dollars per million tokens; the scoring model's prices when left out."""
    if not usage:
        return 0
    price_in, price_out = prices or (_env_float("MODEL_USD_PER_MTOK_IN", 3.0), _env_float("MODEL_USD_PER_MTOK_OUT", 15.0))
    plain = usage.get("inputTokens", 0) or 0
    cache_read = usage.get("cacheReadInputTokens", 0) or 0
    cache_write = usage.get("cacheWriteInputTokens", 0) or 0
    out = usage.get("outputTokens", 0) or 0
    # Cache reads cost a tenth of normal input, cache writes a quarter more.
    input_cost = (plain + cache_read * 0.1 + cache_write * 1.25) * price_in
    return round(input_cost + out * price_out)  # tokens x $/M tokens is already micro-dollars


def record(profile_id: str, usage: dict | None, prices: tuple[float, float] | None = None) -> int:
    """Adds one call's cost to this month's total. Returns the cost in micro-dollars."""
    micros = cost_micros(usage, prices)
    if micros:
        store.add_usage(profile_id, f"usd-{month()}", micros)
    return micros


def month_spent_micros(profile_id: str) -> int:
    return store.usage(profile_id, f"usd-{month()}")


def budget_micros() -> int:
    """The monthly limit. 0 or less means no limit."""
    return round(_env_float("MODEL_MONTHLY_BUDGET_USD", 15.0) * MICROS)


def remaining_micros(profile_id: str) -> int | None:
    """Micro-dollars left this month, or None when there is no limit."""
    limit = budget_micros()
    if limit <= 0:
        return None
    return max(limit - month_spent_micros(profile_id), 0)
