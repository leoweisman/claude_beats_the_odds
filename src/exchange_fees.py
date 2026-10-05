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
"""

import math

KALSHI_KEY = "kalshi"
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
