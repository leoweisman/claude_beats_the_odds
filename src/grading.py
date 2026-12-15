"""
Grading and closing line value (CLV) for the CFB Betting Analysis Agent.

This module is pure calculation — no API calls, no database. The nightly
results job and the manual grading command both call these functions, so
a pick is graded the same way no matter how the score was obtained.

Grading (from the final score):
  - spread:    the picked team's margin plus the line; above 0 wins, 0 pushes
  - total:     combined score vs. the line; landing on the line pushes
  - moneyline: the picked team must win outright; a tie pushes

CLV — did the pick beat the closing line? Two values per pick, both taken
from the same closing odds snapshot:
  - same-book CLV: vs. the closing line at the book where the pick was made
  - consensus CLV: vs. the median closing line across all configured books

CLV units depend on the bet type:
  - spread / total: POINTS the line moved in the pick's favour. Taking
    Auburn +10.5 that closes +9.5 is +1.0; taking Over 47.5 that closes
    49 is +1.5. Positive is good.
  - moneyline: change in implied win probability (0.03 = 3 percentage
    points). Taking +150 (40.0%) that closes +130 (43.5%) is +0.035.

CLV % — the main CLV number, the same for every bet type. It compares the
pick's price with the closing price for the SAME bet (same side, same
line), with no adjustment for the bookmaker's margin:

    CLV % = (pick's decimal odds / closing decimal odds) - 1

Taking -110 (1.909) on a bet that closes -145 (1.690) is +13.0%. If the
line moved, the closing price at the pick's line comes from that book's
alternate lines. Alternate lines carry a bigger margin than main lines,
which flatters CLV % a little on picks whose line moved.
"""

import statistics
from dataclasses import dataclass, field
from typing import Any, Optional

from src.data_models import Pick

# Which The-Odds-API market holds each bet type
MARKET_KEYS = {"spread": "spreads", "total": "totals", "moneyline": "h2h"}

# Where the other lines (not the main one) for spreads and totals are
ALT_MARKET_KEYS = {"spread": "alternate_spreads", "total": "alternate_totals"}

# A consensus price built from fewer books than this is noted in the email
MIN_CONSENSUS_BOOKS = 3


class GradingError(Exception):
    """A pick can't be graded or compared to a closing line. The message says why."""


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def grade_pick(pick: Pick, home_score: int, away_score: int) -> str:
    """
    Decide whether a pick won, lost, or pushed, from the final score.

    Args:
        pick: The pick to grade. Needs selection_side (and line, unless
            it's a moneyline).
        home_score: Final home team score.
        away_score: Final away team score.

    Returns:
        'win', 'loss', or 'push'.

    Raises:
        GradingError: If the pick is missing the side or line needed to grade it.
    """
    side = pick.selection_side
    if pick.bet_type == "total":
        if side not in ("over", "under") or pick.line is None:
            raise GradingError("total pick has no over/under side or no line recorded")
        difference = (home_score + away_score) - pick.line
        if side == "under":
            difference = -difference

    elif pick.bet_type == "spread":
        if side not in ("home", "away") or pick.line is None:
            raise GradingError("spread pick has no team side or no line recorded")
        margin = home_score - away_score if side == "home" else away_score - home_score
        difference = margin + pick.line

    elif pick.bet_type == "moneyline":
        if side not in ("home", "away"):
            raise GradingError("moneyline pick has no team side recorded")
        difference = home_score - away_score if side == "home" else away_score - home_score

    else:
        raise GradingError(f"unknown bet type '{pick.bet_type}'")

    if difference > 0:
        return "win"
    if difference < 0:
        return "loss"
    return "push"


# ---------------------------------------------------------------------------
# Closing lines and CLV
# ---------------------------------------------------------------------------

@dataclass
class ClosingLines:
    """Closing numbers for one pick, read from a closing odds snapshot."""

    # Same book as the pick (None if that book had no closing line)
    closing_line: Optional[float] = None
    closing_odds: Optional[int] = None
    clv_same_book: Optional[float] = None
    # Median across all configured books that had a closing line
    consensus_closing_line: Optional[float] = None
    consensus_closing_odds: Optional[float] = None
    clv_consensus: Optional[float] = None
    # Which books the consensus was built from
    books_used: list[str] = field(default_factory=list)
    # Problems worth flagging in the post-mortem email (empty if none)
    notes: list[str] = field(default_factory=list)


def american_to_probability(odds: float) -> float:
    """Convert American odds to implied probability (e.g. -110 -> 0.5238)."""
    if odds == 0:
        raise ValueError("American odds cannot be 0.")
    if odds < 0:
        return abs(odds) / (abs(odds) + 100.0)
    return 100.0 / (odds + 100.0)


def probability_to_american(probability: float) -> float:
    """Convert an implied probability back to American odds (0.5238 -> -110)."""
    if not 0 < probability < 1:
        raise ValueError("Probability must be between 0 and 1.")
    if probability > 0.5:
        return -100.0 * probability / (1.0 - probability)
    # Exactly 50% is even money, written +100
    return 100.0 * (1.0 - probability) / probability


def calculate_line_clv(pick: Pick, closing_line: Optional[float], closing_odds: Optional[float]) -> float:
    """
    Calculate CLV for a pick against one closing line.

    Args:
        pick: The pick (its line, odds, side, and bet type are used).
        closing_line: Closing spread/total for the SAME side as the pick
            (ignored for moneylines).
        closing_odds: Closing price for the same side (used for moneylines).

    Returns:
        Points for spreads and totals, implied-probability change for
        moneylines. Positive means the pick beat the close.

    Raises:
        GradingError: If the numbers needed aren't available.
    """
    if pick.bet_type == "moneyline":
        if closing_odds is None:
            raise GradingError("no closing price")
        return american_to_probability(closing_odds) - american_to_probability(pick.paid_odds or pick.odds)

    if pick.line is None or closing_line is None:
        raise GradingError("no pick line or closing line")

    if pick.bet_type == "spread":
        # Spread lines are from the picked team's point of view, so a smaller
        # closing number is better for us: -3.5 closing -5 is +1.5; +10.5
        # closing +9.5 is +1.0.
        return pick.line - closing_line

    if pick.selection_side == "over":
        return closing_line - pick.line
    return pick.line - closing_line  # under


def find_closing_lines(
    pick: Pick,
    closing_game: Optional[dict[str, Any]],
    bookmaker_keys: list[str],
) -> ClosingLines:
    """
    Read a pick's closing lines from a closing odds snapshot and compute both CLVs.

    Args:
        pick: The pick to evaluate.
        closing_game: The game's dict from the closing (historical) odds
            snapshot, or None if the game wasn't in the snapshot.
        bookmaker_keys: The configured bookmakers (consensus is the median
            across whichever of these had a closing line).

    Returns:
        ClosingLines. Fields that couldn't be determined are left as None and
        explained in `notes`; the consensus is still filled in when the pick's
        own book is missing.
    """
    closing = ClosingLines()
    if pick.selection_side is None:
        closing.notes.append("pick has no side recorded, so it can't be compared to a closing line")
        return closing
    if closing_game is None:
        closing.notes.append("game not found in the closing odds snapshot")
        return closing

    outcome_name = _outcome_name(pick, closing_game)
    market_key = MARKET_KEYS.get(pick.bet_type)
    is_moneyline = pick.bet_type == "moneyline"

    # Collect each configured book's closing (line, price) for the picked side
    by_book: dict[str, tuple[Optional[float], int]] = {}
    for bookmaker in closing_game.get("bookmakers", []):
        key = bookmaker.get("key", "")
        if key not in bookmaker_keys:
            continue
        for market in bookmaker.get("markets", []):
            if market.get("key") != market_key:
                continue
            for outcome in market.get("outcomes", []):
                if outcome.get("name") != outcome_name or outcome.get("price") is None:
                    continue
                point = outcome.get("point")
                if is_moneyline or point is not None:
                    by_book[key] = (None if is_moneyline else float(point), outcome["price"])

    # Same book as the pick
    if pick.bookmaker_key in by_book:
        closing.closing_line, closing.closing_odds = by_book[pick.bookmaker_key]
        closing.clv_same_book = round(
            calculate_line_clv(pick, closing.closing_line, closing.closing_odds), 4
        )
    else:
        book = pick.bookmaker or pick.bookmaker_key or "the pick's book"
        closing.notes.append(f"{book} had no closing line, so same-book CLV is blank")

    # Consensus: median across every configured book with a closing line
    if by_book:
        closing.books_used = sorted(by_book)
        probabilities = [american_to_probability(price) for _, price in by_book.values()]
        closing.consensus_closing_odds = round(
            probability_to_american(statistics.median(probabilities)), 1
        )
        if not is_moneyline:
            closing.consensus_closing_line = statistics.median(
                line for line, _ in by_book.values()
            )
        closing.clv_consensus = round(
            calculate_line_clv(pick, closing.consensus_closing_line, closing.consensus_closing_odds),
            4,
        )
    else:
        closing.notes.append("no configured book had a closing line, so consensus CLV is blank")

    return closing


def format_clv(pick: Pick, clv: Optional[float]) -> str:
    """Format a CLV value for display: '+1.5 pts', '-2.1%', or 'n/a'."""
    if clv is None:
        return "n/a"
    if pick.bet_type == "moneyline":
        return f"{clv * 100:+.1f}%"
    return f"{clv:+g} pts"


# ---------------------------------------------------------------------------
# CLV % — the pick's price vs. the closing price at the same line
# ---------------------------------------------------------------------------

@dataclass
class ClosingPrices:
    """Closing prices for the exact bet a pick made (same side, same line)."""

    # Same book as the pick (None if that book had no price for this line)
    same_book_price: Optional[int] = None
    clv_pct_same_book: Optional[float] = None
    # Median across the configured books that had a price for this line
    consensus_price: Optional[float] = None
    clv_pct_consensus: Optional[float] = None
    books_used: list[str] = field(default_factory=list)
    # Problems worth flagging in the post-mortem email (empty if none)
    notes: list[str] = field(default_factory=list)


def american_to_decimal(odds: float) -> float:
    """Convert American odds to decimal odds (-110 -> 1.909, +150 -> 2.5)."""
    if odds == 0:
        raise ValueError("American odds cannot be 0.")
    if odds < 0:
        return 1.0 + 100.0 / abs(odds)
    return 1.0 + odds / 100.0


def calculate_price_clv(pick_odds: float, closing_odds: float) -> float:
    """
    CLV % for one pick: how much better (or worse) its price was than the close.

    Both prices must be for the same bet (same side and line).

    Args:
        pick_odds: American odds the pick was made at.
        closing_odds: American closing odds for the same bet.

    Returns:
        A fraction: 0.13 means the pick's price paid 13% more than the
        closing price. Positive is good.
    """
    return american_to_decimal(pick_odds) / american_to_decimal(closing_odds) - 1.0


def _team_name(pick: Pick, game: dict[str, Any], side: str) -> Optional[str]:
    """
    The odds data's name for the team on `side` ('home' or 'away') OF THE PICK: the pick's own team name when
    the data uses it, whatever the data calls home. The odds feed can list a neutral-site game's teams the other
    way round from one pull to the next (Army–Navy, Week 15, 2026: Army at home when it was analyzed, Navy at the
    close), so positions are only the fallback (Dec 15, 2026).
    """
    names = {game.get("home_team"), game.get("away_team")}
    mine = pick.home_team if side == "home" else pick.away_team
    if mine in names:
        return mine
    return game.get("home_team" if side == "home" else "away_team", mine)


def _outcome_name(pick: Pick, game: dict[str, Any]) -> Optional[str]:
    """The outcome name the odds data uses for a pick's side (its team by name; see _team_name)."""
    side = pick.selection_side or ""
    if side in ("home", "away"):
        return _team_name(pick, game, side)
    return {"over": "Over", "under": "Under"}.get(side)


def prices_at_pick_line(
    pick: Pick,
    games: list[Optional[dict[str, Any]]],
    bookmaker_keys: list[str],
) -> dict[str, int]:
    """
    Each configured book's closing price for the exact bet a pick made.

    Main and alternate markets are merged: some books (DraftKings, for one)
    leave their main line out of their alternate lines, so a book's price
    for the pick's line may be in either market.

    Args:
        pick: The pick.
        games: The game's dicts from closing snapshots — usually the main
            snapshot and the alternate-lines snapshot. None entries are skipped.
        bookmaker_keys: The configured bookmakers.

    Returns:
        {bookmaker key: American price} for every book offering that exact bet.
    """
    markets = [MARKET_KEYS.get(pick.bet_type), ALT_MARKET_KEYS.get(pick.bet_type)]
    is_moneyline = pick.bet_type == "moneyline"
    prices: dict[str, int] = {}

    for game in games:
        if not game:
            continue
        name = _outcome_name(pick, game)
        for bookmaker in game.get("bookmakers", []):
            key = bookmaker.get("key", "")
            if key not in bookmaker_keys or key in prices:
                continue
            for market in bookmaker.get("markets", []):
                if market.get("key") not in markets:
                    continue
                for outcome in market.get("outcomes", []):
                    if outcome.get("name") != name or outcome.get("price") is None:
                        continue
                    point = outcome.get("point")
                    if is_moneyline or (
                        point is not None and pick.line is not None and float(point) == pick.line
                    ):
                        prices[key] = outcome["price"]
    return prices


def needs_alternate_lines(
    pick: Pick,
    main_game: Optional[dict[str, Any]],
    bookmaker_keys: list[str],
) -> bool:
    """
    Do we need the alternate lines to price this pick at the close?

    Yes for a spread or total when some configured book posted a main
    closing line for the picked side that isn't the pick's line (the line
    moved, or that book was on a different number). Moneylines never do.
    """
    if pick.bet_type not in ALT_MARKET_KEYS or main_game is None or pick.line is None:
        return False
    name = _outcome_name(pick, main_game)
    for bookmaker in main_game.get("bookmakers", []):
        if bookmaker.get("key", "") not in bookmaker_keys:
            continue
        for market in bookmaker.get("markets", []):
            if market.get("key") != MARKET_KEYS[pick.bet_type]:
                continue
            for outcome in market.get("outcomes", []):
                point = outcome.get("point")
                if outcome.get("name") == name and point is not None and float(point) != pick.line:
                    return True
    return False


def find_closing_prices(
    pick: Pick,
    games: list[Optional[dict[str, Any]]],
    bookmaker_keys: list[str],
) -> ClosingPrices:
    """
    Find the closing prices for a pick's exact bet and compute both CLV % values.

    Args:
        pick: The pick to evaluate.
        games: The game's dicts from the closing snapshots (main, and
            alternate lines if they were needed).
        bookmaker_keys: The configured bookmakers.

    Returns:
        ClosingPrices. Values that couldn't be determined are None and
        explained in `notes`.
    """
    closing = ClosingPrices()
    if pick.selection_side is None:
        closing.notes.append("pick has no side recorded, so it can't be compared to a closing price")
        return closing
    if pick.bet_type != "moneyline" and pick.line is None:
        closing.notes.append("pick has no line recorded, so it can't be compared to a closing price")
        return closing

    prices = prices_at_pick_line(pick, games, bookmaker_keys)
    line_text = "this bet" if pick.bet_type == "moneyline" else f"the pick's line ({pick.selection})"

    if pick.bookmaker_key in prices:
        closing.same_book_price = prices[pick.bookmaker_key]
        closing.clv_pct_same_book = round(calculate_price_clv(pick.paid_odds or pick.odds, closing.same_book_price), 4)
    else:
        book = pick.bookmaker or pick.bookmaker_key or "the pick's book"
        closing.notes.append(f"{book} had no closing price for {line_text}, so same-book CLV % is blank")

    if prices:
        closing.books_used = sorted(prices)
        # Median of implied probabilities, the same way the consensus line is built
        median_probability = statistics.median(american_to_probability(p) for p in prices.values())
        closing.consensus_price = round(probability_to_american(median_probability), 1)
        closing.clv_pct_consensus = round(american_to_decimal(pick.paid_odds or pick.odds) * median_probability - 1.0, 4)
    else:
        closing.notes.append(f"no configured book had a closing price for {line_text}, so CLV % is blank")

    return closing


def format_clv_pct(value: Optional[float]) -> str:
    """Format a CLV % value for display: '+13.0%' or 'n/a'."""
    return "n/a" if value is None else f"{value * 100:+.1f}%"


# ---------------------------------------------------------------------------
# Pinnacle — a closing benchmark only (the operator's choice, October 2026)
# ---------------------------------------------------------------------------
#
# Pinnacle isn't available in New York, so it is never a pick book and its
# odds are never shown to a deep dive. It is added only to the closing-odds
# requests (as one more named book, at no extra cost) and used for one
# extra, secondary CLV number. Because Pinnacle's margin is smaller than
# our books', its closing price is first turned into a fair (no-vig) win
# chance using both sides at the pick's line:
#
#     fair chance = this side's implied chance / (both sides' implied chances added)
#     Pinnacle CLV % = pick's decimal odds × fair chance − 1
#
# This is on a different scale from the other CLV % numbers: it estimates
# the bet's expected value against a fair price, so 0 is break-even and a
# −110 bet whose line never moved (Pinnacle −105/−105, fair chance 50%)
# shows about −4.5%. Positive means the pick beat a fair price, margin and
# all. The plain version (pick price vs. Pinnacle's price, like the other
# CLV % numbers) is kept alongside it. If Pinnacle had no price at the
# pick's line (main or alternate), or only one side, both are blank (NM).

BENCHMARK_BOOK = "pinnacle"


@dataclass
class BenchmarkPrice:
    """Pinnacle's closing prices for a pick's exact bet and the CLV % against its fair price."""

    price: Optional[int] = None            # Pinnacle's closing price for the pick's side and line
    other_price: Optional[int] = None      # ... and for the other side at the same line
    fair_probability: Optional[float] = None
    clv_pct: Optional[float] = None        # vs. the fair price (the reported number)
    clv_pct_plain: Optional[float] = None  # vs. Pinnacle's price as posted
    note: str = ""                         # why the number is blank, if it is


def _other_side_price(pick: Pick, games: list[Optional[dict[str, Any]]], book: str) -> Optional[int]:
    """A book's closing price for the opposite side of a pick's bet at the same line."""
    markets = [MARKET_KEYS.get(pick.bet_type), ALT_MARKET_KEYS.get(pick.bet_type)]
    for game in games:
        if not game:
            continue
        name = {
            "home": _team_name(pick, game, "away"),
            "away": _team_name(pick, game, "home"),
            "over": "Under",
            "under": "Over",
        }.get(pick.selection_side or "")
        # The other team's spread is the same number with the sign flipped; a total keeps its number
        point = None
        if pick.bet_type == "spread" and pick.line is not None:
            point = -pick.line
        elif pick.bet_type == "total":
            point = pick.line
        for bookmaker in game.get("bookmakers", []):
            if bookmaker.get("key") != book:
                continue
            for market in bookmaker.get("markets", []):
                if market.get("key") not in markets:
                    continue
                for outcome in market.get("outcomes", []):
                    if outcome.get("name") != name or outcome.get("price") is None:
                        continue
                    if pick.bet_type == "moneyline" or (
                        outcome.get("point") is not None and point is not None and float(outcome["point"]) == point
                    ):
                        return outcome["price"]
    return None


def find_benchmark_price(
    pick: Pick,
    games: list[Optional[dict[str, Any]]],
    book: str = BENCHMARK_BOOK,
) -> BenchmarkPrice:
    """
    Pinnacle's closing prices for a pick's exact bet (same side, same line)
    and the pick's CLV % against Pinnacle's fair (no-vig) price.

    Args:
        pick: The pick.
        games: The game's dicts from the closing snapshots (main, and
            alternate lines if they were pulled). None entries are skipped.
        book: The benchmark book's key.

    Returns:
        BenchmarkPrice; clv_pct is None (with a note) when it can't be worked out.
    """
    result = BenchmarkPrice()
    if pick.selection_side is None or (pick.bet_type != "moneyline" and pick.line is None):
        result.note = "pick has no side or line recorded"
        return result
    result.price = prices_at_pick_line(pick, games, [book]).get(book)
    if result.price is None:
        result.note = "Pinnacle had no closing price at the pick's line"
        return result
    result.other_price = _other_side_price(pick, games, book)
    if result.other_price is None:
        result.price = None
        result.note = "Pinnacle had only one side at the pick's line, so its margin can't be removed"
        return result
    this_side = american_to_probability(result.price)
    total = this_side + american_to_probability(result.other_price)
    result.fair_probability = round(this_side / total, 4)
    paid = pick.paid_odds or pick.odds                  # after Novig's fee where it wasn't in the logged price
    result.clv_pct = round(american_to_decimal(paid) * this_side / total - 1.0, 4)
    result.clv_pct_plain = round(calculate_price_clv(paid, result.price), 4)
    return result
