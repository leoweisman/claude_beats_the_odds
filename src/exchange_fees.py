"""
Exchange fees: turning Kalshi's quoted prices into what a bet really pays.

Kalshi quotes contracts in cents (a 51¢ contract pays $1 if it wins) and
charges a taker fee on top, which The-Odds-API's prices leave out:

    fee = 0.07 × contracts × P × (1 − P), rounded up to the next cent

where P is the contract price in dollars. That is $0.07 to $1.75 per 100
contracts, highest at a coin flip (the operator chose taker fees, October
2026 — on big CFB markets we'd be taking the posted price, not making it).

We assume a 100-contract order, so the round-up is a cent per 100 contracts.
Example: quoted −104 (a 51¢ contract) costs 51¢ + 1.75¢ = 52.75¢ to win $1,
which is −112 after the fee.

The adjustment happens once, when odds come in from the API, so every
odds table, pick, play-to price and CLV figure uses the after-fee price.
Each adjusted outcome keeps the quoted price as `quoted_price`, and the
book is marked `fee_adjusted`.

Prices that aren't real are dropped first (`screen_prices`), so no deep
dive, pick or CLV figure can use them; each dropped market is listed under
the book's `dropped_markets` with the reason:
  - any book: a price of -100000 or beyond, which the API uses when nobody
    is offering that side;
  - exchanges (Kalshi, Novig): a side at 2¢ or less / 98¢ or more (+4900 /
    -4900 or beyond), where Kalshi's 1¢ floor and 99¢ ceiling and thin order
    books mean the price says nothing about the real odds; a market with
    only one side; or two sides adding to more than 15% vig, which is an
    empty order book rather than a market.

Alternate-line markets (alternate_spreads, alternate_totals) hold every
line a book offers, often 50 or more prices, so they are judged one line
at a time: each line's pair of prices (Over/Under at the same total, or the
two teams at +X/-X) gets the checks above on its own, and only the lines
that fail are dropped. Judging the whole market at once threw away every
good line whenever one far-off line was empty (fixed October 2026).
"""

import math

KALSHI_KEY = "kalshi"
EXCHANGE_KEYS = {"kalshi", "novig"}
NO_OFFER_PRICE = 100000        # |price| at or beyond this means nobody is offering that side
EXCHANGE_EXTREME_PRICE = 4900  # exchange sides at +4900/-4900 or beyond (2¢ / 98¢) are dropped
EXCHANGE_MAX_HOLD = 0.15       # an exchange market whose two sides add to more than this is empty
KALSHI_FEE_RATE = 0.07
ORDER_CONTRACTS = 100
FEE_NOTE = "Kalshi taker fee included: 0.07 × P × (1 − P) per contract, 100-contract order"


def american_to_probability(american: float) -> float:
    """The break-even win chance of an American price (−104 → 0.5098)."""
    return -american / (-american + 100) if american < 0 else 100 / (american + 100)


def probability_to_american(prob: float) -> int:
    """
    The American price whose break-even win chance is `prob`, rounded to a
    whole number (0.5275 → −112).
    """
    if prob >= 0.5:
        return round(-100 * prob / (1 - prob))
    return round(100 * (1 - prob) / prob)


def kalshi_fee_per_contract(price: float) -> float:
    """Taker fee per contract, in dollars, for a contract priced `price` (0.51 → 0.0175)."""
    cents_per_order = math.ceil(round(KALSHI_FEE_RATE * ORDER_CONTRACTS * price * (1 - price) * 100, 6))
    return cents_per_order / 100 / ORDER_CONTRACTS


def kalshi_after_fee(quoted_american: float) -> int:
    """
    A Kalshi price as quoted by The-Odds-API, turned into the American price
    it really pays once the taker fee is added.

    The quoted price is first turned back into the whole-cent contract price
    Kalshi actually posts (−104 → 51¢), since the API's American number is
    rounded.
    """
    price = round(american_to_probability(quoted_american), 2)
    price = min(max(price, 0.01), 0.99)
    return probability_to_american(price + kalshi_fee_per_contract(price))


def _problem(bookmaker_key: str, market: dict) -> str:
    """Why this market's prices can't be used, or '' if they can."""
    prices = [o.get("quoted_price", o.get("price")) for o in market.get("outcomes", [])]
    if not prices or any(not isinstance(p, (int, float)) for p in prices):
        return "missing price"
    if any(abs(p) >= NO_OFFER_PRICE for p in prices):
        return "no offer on one side (-100000)"
    if bookmaker_key not in EXCHANGE_KEYS:
        return ""
    if any(abs(p) >= EXCHANGE_EXTREME_PRICE for p in prices):
        return "contract at 2¢/98¢ or beyond (price floor/ceiling, not real odds)"
    if len(prices) != 2:
        return "only one side offered"
    hold = sum(american_to_probability(p) for p in prices) - 1
    if hold > EXCHANGE_MAX_HOLD:
        return f"sides add to {hold:.0%} vig (empty order book)"
    return ""


def _line_pairs(market: dict) -> list[list[dict]]:
    """
    An alternate-line market's outcomes grouped into lines: Over/Under at the
    same total, or each team's +X with the other team's -X. A price with no
    partner forms a line of one (which the exchange check then drops).
    """
    names = sorted({o.get("name", "") for o in market.get("outcomes", [])})
    groups: dict[object, list[dict]] = {}
    for outcome in market.get("outcomes", []):
        point = outcome.get("point")
        if market.get("key") == "alternate_spreads" and isinstance(point, (int, float)) and names:
            key = point if outcome.get("name") == names[0] else -point    # +X on one team pairs with -X on the other
        else:
            key = point
        groups.setdefault(key, []).append(outcome)
    return list(groups.values())


def _snapshot(outcomes: list[dict]) -> list[dict]:
    return [{k: o.get(k) for k in ("name", "point", "price")} for o in outcomes]


def screen_prices(bookmaker: dict) -> dict:
    """
    One bookmaker's odds with unusable markets removed (see the module notes).
    Each removed market (or, in an alternate-line market, each removed line)
    is recorded in `dropped_markets` with its prices and the reason. A book
    with nothing wrong comes back unchanged.
    """
    book = bookmaker.get("key", "")
    keep, dropped = [], []
    for market in bookmaker.get("markets", []):
        if str(market.get("key", "")).startswith("alternate_"):
            good = []
            for line in _line_pairs(market):
                reason = _problem(book, dict(market, outcomes=line))
                if reason:
                    dropped.append({"market": market.get("key"), "reason": reason, "outcomes": _snapshot(line)})
                else:
                    good.extend(line)
            if good:
                keep.append(dict(market, outcomes=good))
            continue
        reason = _problem(book, market)
        if reason:
            dropped.append({"market": market.get("key"), "reason": reason,
                            "outcomes": _snapshot(market.get("outcomes", []))})
        else:
            keep.append(market)
    if not dropped:
        return bookmaker
    return dict(bookmaker, markets=keep, dropped_markets=bookmaker.get("dropped_markets", []) + dropped)


def apply_exchange_fees(bookmaker: dict) -> dict:
    """
    One bookmaker's odds with exchange fees included (only Kalshi so far;
    other books come back unchanged). Safe to call twice: an already
    adjusted book is left as it is.
    """
    if bookmaker.get("key") != KALSHI_KEY or bookmaker.get("fee_adjusted"):
        return bookmaker
    adjusted = dict(bookmaker, fee_adjusted=FEE_NOTE, markets=[])
    for market in bookmaker.get("markets", []):
        outcomes = []
        for outcome in market.get("outcomes", []):
            outcome = dict(outcome)
            if isinstance(outcome.get("price"), (int, float)):
                outcome["quoted_price"] = outcome["price"]
                outcome["price"] = kalshi_after_fee(outcome["price"])
            outcomes.append(outcome)
        adjusted["markets"].append(dict(market, outcomes=outcomes))
    return adjusted
