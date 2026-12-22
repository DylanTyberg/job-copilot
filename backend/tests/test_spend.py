import pytest

from app import spend, store


def test_cost_uses_per_million_prices(monkeypatch):
    monkeypatch.delenv("MODEL_USD_PER_MTOK_IN", raising=False)
    monkeypatch.delenv("MODEL_USD_PER_MTOK_OUT", raising=False)
    # 3,000 input tokens at $3 per million is $0.009; 500 output tokens at $15 per million is $0.0075
    assert spend.cost_micros({"inputTokens": 3000, "outputTokens": 500}) == 16_500
    monkeypatch.setenv("MODEL_USD_PER_MTOK_IN", "1")
    monkeypatch.setenv("MODEL_USD_PER_MTOK_OUT", "5")
    assert spend.cost_micros({"inputTokens": 3000, "outputTokens": 500}) == 5_500


def test_cache_tokens_are_priced_differently(monkeypatch):
    monkeypatch.delenv("MODEL_USD_PER_MTOK_IN", raising=False)
    monkeypatch.delenv("MODEL_USD_PER_MTOK_OUT", raising=False)
    got = spend.cost_micros({"inputTokens": 0, "cacheReadInputTokens": 10_000, "cacheWriteInputTokens": 1_000})
    assert got == round(10_000 * 0.1 * 3 + 1_000 * 1.25 * 3)


@pytest.mark.parametrize("usage", [None, {}, {"inputTokens": None}])
def test_missing_usage_costs_nothing(usage):
    assert spend.cost_micros(usage) == 0


def test_a_bad_price_setting_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("MODEL_USD_PER_MTOK_IN", "not a number")
    assert spend.cost_micros({"inputTokens": 1000}) == 3_000


def test_spend_adds_up_per_profile_and_month():
    spend.record("me", {"inputTokens": 1000, "outputTokens": 100})
    spend.record("me", {"inputTokens": 1000, "outputTokens": 100})
    spend.record("demo", {"inputTokens": 1000, "outputTokens": 100})
    assert spend.month_spent_micros("me") == 2 * (3_000 + 1_500)
    assert spend.month_spent_micros("demo") == 4_500
    store.add_usage("me", "usd-2020-01", 999)       # another month does not count
    assert spend.month_spent_micros("me") == 9_000


def test_budget_and_remaining(monkeypatch):
    monkeypatch.setenv("MODEL_MONTHLY_BUDGET_USD", "0.01")
    assert spend.budget_micros() == 10_000 and spend.remaining_micros("me") == 10_000
    spend.record("me", {"inputTokens": 1000, "outputTokens": 100})    # 4,500
    assert spend.remaining_micros("me") == 5_500
    spend.record("me", {"inputTokens": 5000})
    assert spend.remaining_micros("me") == 0                          # never negative
    monkeypatch.setenv("MODEL_MONTHLY_BUDGET_USD", "0")
    assert spend.remaining_micros("me") is None                       # 0 means no limit
