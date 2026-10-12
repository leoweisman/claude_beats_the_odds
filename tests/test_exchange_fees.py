"""Tests for the Kalshi taker-fee adjustment (the math must be right: it sets every Kalshi price)."""

import pytest

from src.exchange_fees import (
    apply_exchange_fees,
    screen_prices,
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


def _book(key, market, *prices):
    return {"key": key, "markets": [{"key": market, "outcomes": [
        {"name": f"Side {i}", "price": p} for i, p in enumerate(prices)]}]}


@pytest.mark.parametrize("key, prices, reason", [
    ("kalshi", (9900, -100000), "no offer"),        # Stanford/Notre Dame: 1¢ floor, nobody selling the favourite
    ("fanduel", (6000, -100000), "no offer"),       # any book's -100000 is a placeholder
    ("novig", (-100000, -33233), "no offer"),       # both sides "favourites": an empty book
    ("kalshi", (4900, -6000), "2¢/98¢"),            # floor/ceiling prices say nothing about the odds
    ("novig", (-150, -140), "vig"),                 # 18% vig: an empty order book, not a market
    ("kalshi", (-110,), "one side"),
])
def test_unusable_prices_are_dropped_with_a_reason(key, prices, reason):
    screened = screen_prices(_book(key, "h2h", *prices))
    assert screened["markets"] == []
    assert reason in screened["dropped_markets"][0]["reason"]
    assert [o["price"] for o in screened["dropped_markets"][0]["outcomes"]] == list(prices)


@pytest.mark.parametrize("key, prices", [
    ("fanatics", (3500, -12000)),   # a sportsbook's real long price stays
    ("kalshi", (2400, -3000)),      # a real exchange longshot inside the 2¢/98¢ limits stays
    ("novig", (113, -125)),         # a wide-ish but real exchange market stays
])
def test_real_prices_are_kept(key, prices):
    book = _book(key, "h2h", *prices)
    assert screen_prices(book) is book


def test_the_screen_reads_kalshis_quoted_price_not_the_after_fee_one():
    book = apply_exchange_fees(_book("kalshi", "h2h", 4800, -5500))   # quoted -5500 is past the limit
    assert screen_prices(book)["markets"] == []


def _alt(key, market, outcomes):
    return {"key": key, "markets": [{"key": market, "outcomes": [
        {"name": n, "point": pt, "price": pr} for n, pt, pr in outcomes]}]}


def test_alternate_totals_are_screened_one_line_at_a_time():
    # Novig's real Iowa/Washington ladder: one empty far line must not sink Under 41.5
    book = _alt("novig", "alternate_totals", [
        ("Over", 34.5, -100000), ("Under", 34.5, 199),     # empty: dropped
        ("Over", 41.5, 108), ("Under", 41.5, -113),        # real: kept
        ("Over", 63.5, 6000), ("Under", 63.5, -9000),      # past 2¢/98¢: dropped
    ])
    screened = screen_prices(book)
    kept = screened["markets"][0]["outcomes"]
    assert [(o["name"], o["point"], o["price"]) for o in kept] == [("Over", 41.5, 108), ("Under", 41.5, -113)]
    assert [d["outcomes"][0]["point"] for d in screened["dropped_markets"]] == [34.5, 63.5]


def test_alternate_spreads_pair_each_team_with_the_other_side():
    book = _alt("novig", "alternate_spreads", [
        ("Indiana Hoosiers", -7.5, -117), ("Nebraska Cornhuskers", 7.5, 113),     # one line
        ("Indiana Hoosiers", 7.5, -900), ("Nebraska Cornhuskers", -7.5, 809),     # the other way round
        ("Indiana Hoosiers", -20.5, 400),                                         # no partner: dropped
    ])
    screened = screen_prices(book)
    kept = {(o["name"], o["point"]) for o in screened["markets"][0]["outcomes"]}
    assert kept == {("Indiana Hoosiers", -7.5), ("Nebraska Cornhuskers", 7.5),
                    ("Indiana Hoosiers", 7.5), ("Nebraska Cornhuskers", -7.5)}
    assert len(screened["dropped_markets"]) == 1 and "one side" in screened["dropped_markets"][0]["reason"]


def test_a_sportsbook_alternate_market_loses_only_its_empty_lines():
    book = _alt("draftkings", "alternate_totals", [("Over", 40.5, -110), ("Under", 40.5, -110),
                                                  ("Over", 30.5, -100000), ("Under", 30.5, 900)])
    screened = screen_prices(book)
    assert [o["point"] for o in screened["markets"][0]["outcomes"]] == [40.5, 40.5]


def test_an_alternate_market_with_no_good_line_is_removed():
    book = _alt("novig", "alternate_totals", [("Over", 70.5, -100000), ("Under", 70.5, 9000)])
    assert screen_prices(book)["markets"] == []
