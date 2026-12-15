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

Novig (from Dec 1, 2026; before then its pregame straight bets had no fee)
charges pregame takers 0.03 × P × (1 − P) per contract, to the
hundred-thousandth of a dollar (no rounding up to the cent), where P is the
contract price (Novig posts half-cent steps). The-Odds-API's Novig prices
leave it out: checked Dec 15, 2026 on ~15,000 saved prices, which sit on
Novig's half-cent steps before and after Dec 1 with no fee in them. It is
added to prices taken from Dec 1, 12:00 AM ET on, judged by each pull's own
time, so historical pulls of earlier moments stay fee-free. Saved odds files
from before this fix (Dec 15, 2026) hold Novig without it; the loaders add it
(`fee_adjust_games`), and `fee_adjusted` keeps it from being added twice.
Example: quoted +100 (50¢) costs 50.75¢ to win $1, which is −103.

Novig picks logged from Dec 1 until this fix carry the quoted price (append-
only); their P/L and closing values use the after-fee price
(`Pick.paid_odds`, set when picks are read from the database).

Alternate-line markets (alternate_spreads, alternate_totals) hold every
line a book offers, often 50 or more prices, so they are judged one line
at a time: each line's pair of prices (Over/Under at the same total, or the
two teams at +X/-X) gets the checks above on its own, and only the lines
that fail are dropped. Judging the whole market at once threw away every
good line whenever one far-off line was empty (fixed October 2026).
"""

import math
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

KALSHI_KEY = "kalshi"
EXCHANGE_KEYS = {"kalshi", "novig"}
NO_OFFER_PRICE = 100000        # |price| at or beyond this means nobody is offering that side
EXCHANGE_EXTREME_PRICE = 4900  # exchange sides at +4900/-4900 or beyond (2¢ / 98¢) are dropped
EXCHANGE_MAX_HOLD = 0.15       # an exchange market whose two sides add to more than this is empty
KALSHI_FEE_RATE = 0.07
ORDER_CONTRACTS = 100
FEE_NOTE = "Kalshi taker fee included: 0.07 × P × (1 − P) per contract, 100-contract order"
NOVIG_KEY = "novig"
NOVIG_PREGAME_RATE = 0.03
NOVIG_FEE_START = datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)      # Dec 1, 2026, 12:00 AM ET
# Novig picks logged before this moment carry the quoted (fee-free) price; set when the fix was merged
NOVIG_FEE_LOGGED_FROM = datetime(2026, 12, 15, 21, 0, tzinfo=timezone.utc)
NOVIG_FEE_NOTE = "Novig pregame taker fee included: 0.03 × P × (1 − P) per contract (from Dec 1, 2026)"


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


def novig_fee_applies(as_of: Optional[datetime]) -> bool:
    """Whether Novig's pregame taker fee applies to prices taken at `as_of` (None: now)."""
    when = as_of or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when >= NOVIG_FEE_START


def novig_after_fee(quoted_american: float) -> int:
    """
    A Novig price as quoted by The-Odds-API, turned into the American price it really pays with the pregame
    taker fee (+100 → −103; −110 → −113; +203 → +197). The quoted number is first turned back into Novig's
    half-cent contract price when one matches it (the API's American number is rounded).
    """
    p = american_to_probability(quoted_american)
    half = round(p * 200) / 200
    if 0 < half < 1 and probability_to_american(half) == round(quoted_american):
        p = half
    p = min(max(p, 0.005), 0.995)
    return probability_to_american(p + NOVIG_PREGAME_RATE * p * (1 - p))


def paid_odds_for(bookmaker_key: str, odds: int, logged_at: Optional[datetime]) -> Optional[int]:
    """
    The after-fee price of a pick logged at Novig's quoted price (from Dec 1, 2026 until the fix), else None.
    Picks logged after the fix already carry the after-fee price.
    """
    if bookmaker_key != NOVIG_KEY or logged_at is None:
        return None
    when = logged_at if logged_at.tzinfo else logged_at.replace(tzinfo=timezone.utc)
    if NOVIG_FEE_START <= when < NOVIG_FEE_LOGGED_FROM:
        return novig_after_fee(odds)
    return None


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


def apply_exchange_fees(bookmaker: dict, as_of: Optional[datetime] = None) -> dict:
    """
    One bookmaker's odds with exchange fees included: Kalshi always, Novig for prices taken from Dec 1, 2026
    on (`as_of`, the pull's time; None means now). Other books come back unchanged. Safe to call twice: an
    already adjusted book is left as it is.
    """
    key = bookmaker.get("key")
    if bookmaker.get("fee_adjusted"):
        return bookmaker
    if key == KALSHI_KEY:
        convert, note = kalshi_after_fee, FEE_NOTE
    elif key == NOVIG_KEY and novig_fee_applies(as_of):
        convert, note = novig_after_fee, NOVIG_FEE_NOTE
    else:
        return bookmaker
    adjusted = dict(bookmaker, fee_adjusted=note, markets=[])
    for market in bookmaker.get("markets", []):
        outcomes = []
        for outcome in market.get("outcomes", []):
            outcome = dict(outcome)
            if isinstance(outcome.get("price"), (int, float)):
                outcome["quoted_price"] = outcome["price"]
                outcome["price"] = convert(outcome["price"])
            outcomes.append(outcome)
        adjusted["markets"].append(dict(market, outcomes=outcomes))
    return adjusted


def _as_time(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def fee_adjust_game(game: Optional[dict], as_of: Any) -> Optional[dict]:
    """
    A saved game's odds with any exchange fee not yet in them added (saved files from before the Novig fix,
    Dec 15, 2026). `as_of` is when the prices were taken; with no readable time nothing is changed.
    """
    when = _as_time(as_of)
    if not game or when is None or "bookmakers" not in game:
        return game
    books = [apply_exchange_fees(b, when) for b in game["bookmakers"]]
    if all(a is b for a, b in zip(books, game["bookmakers"])):
        return game
    return dict(game, bookmakers=books)


def fee_adjust_games(games: Iterable[dict], as_of: Any) -> list[dict]:
    """fee_adjust_game for every game in a saved file."""
    return [fee_adjust_game(g, as_of) for g in games]
