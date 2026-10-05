"""Tests for the Kalshi taker-fee adjustment (the math must be right: it sets every Kalshi price)."""

import pytest

from src.exchange_fees import (
    apply_exchange_fees,
    kalshi_after_fee,
    kalshi_fee_per_contract,
    probability_to_american,
)


@pytest.mark.parametrize("price, fee", [
    (0.50, 0.0175),   # the maximum: $1.75 per 100 contracts
    (0.51, 0.0175),   # 1.7493 rounds up to $1.75
    (0.40, 0.0168),   # exactly $1.68
    (0.25, 0.0132),   # 1.3125 rounds up to $1.32
    (0.01, 0.0007),   # the minimum: $0.07 per 100 contracts
    (0.99, 0.0007),
])
def test_fee_per_contract(price, fee):
    assert kalshi_fee_per_contract(price) == pytest.approx(fee)


@pytest.mark.parametrize("quoted, after", [
    (+100, -107),   # 50¢ + 1.75¢ = 51.75¢ to win $1
    (-104, -112),   # 51¢ + 1.75¢ = 52.75¢
    (+104, -103),   # 49¢ + 1.75¢ = 50.75¢
    (-122, -131),   # 55¢ + 1.74¢ = 56.74¢
    (+300, +280),   # 25¢ + 1.32¢ = 26.32¢
    (-900, -967),   # 90¢ + 0.63¢ = 90.63¢
])
def test_quoted_price_to_after_fee_price(quoted, after):
    assert kalshi_after_fee(quoted) == after


def test_after_fee_is_always_worse_than_quoted():
    for quoted in list(range(-1000, -100, 7)) + list(range(100, 1000, 7)):
        after = kalshi_after_fee(quoted)
        to_decimal = lambda a: 1 + (100 / -a if a < 0 else a / 100)
        assert to_decimal(after) < to_decimal(quoted)


def test_probability_to_american():
    assert probability_to_american(0.5) == -100
    assert probability_to_american(0.25) == 300


def test_only_kalshi_is_adjusted_and_only_once():
    book = {"key": "kalshi", "title": "Kalshi", "markets": [
        {"key": "h2h", "outcomes": [{"name": "A", "price": 100}, {"name": "B", "price": -104}]}]}
    once = apply_exchange_fees(book)
    assert [o["price"] for o in once["markets"][0]["outcomes"]] == [-107, -112]
    assert book["markets"][0]["outcomes"][0]["price"] == 100     # the original is not changed
    assert apply_exchange_fees(once) == once                     # a second pass does nothing
    fanduel = {"key": "fanduel", "markets": [{"key": "h2h", "outcomes": [{"name": "A", "price": 100}]}]}
    assert apply_exchange_fees(fanduel) is fanduel
