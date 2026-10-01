"""
Tests for grading picks from final scores and for closing line value.

This math decides every result and CLV number in the project, so each
rule gets its own test with numbers that are easy to check by hand.
"""

import pytest

from src.grading import (
    GradingError,
    american_to_probability,
    calculate_line_clv,
    find_closing_lines,
    format_clv,
    grade_pick,
    probability_to_american,
)
from tests.test_pick_logger import make_pick

# Test game: Auburn Tigers (away) at Georgia Bulldogs (home)


def spread(side: str, line: float, **kw):
    team = "Georgia Bulldogs" if side == "home" else "Auburn Tigers"
    return make_pick(bet_type="spread", selection=f"{team} {line:+g}", selection_side=side, line=line, **kw)


def total(side: str, line: float, **kw):
    return make_pick(bet_type="total", selection=f"{side.title()} {line:g}", selection_side=side, line=line, **kw)


def moneyline(side: str, odds: int, **kw):
    team = "Georgia Bulldogs" if side == "home" else "Auburn Tigers"
    return make_pick(bet_type="moneyline", selection=f"{team} ML", selection_side=side, line=None, odds=odds, **kw)


# ─── Grading ─────────────────────────────────────────────────────────


class TestGradeSpread:
    # Georgia 31, Auburn 24: Georgia wins by 7

    def test_favorite_covers(self):
        assert grade_pick(spread("home", -6.5), home_score=31, away_score=24) == "win"

    def test_favorite_wins_but_does_not_cover(self):
        assert grade_pick(spread("home", -7.5), 31, 24) == "loss"

    def test_favorite_lands_exactly_on_the_number(self):
        assert grade_pick(spread("home", -7), 31, 24) == "push"

    def test_underdog_covers_in_a_loss(self):
        assert grade_pick(spread("away", 10.5), 31, 24) == "win"

    def test_underdog_does_not_cover(self):
        assert grade_pick(spread("away", 6.5), 31, 24) == "loss"

    def test_underdog_pushes(self):
        assert grade_pick(spread("away", 7), 31, 24) == "push"

    def test_underdog_wins_outright(self):
        assert grade_pick(spread("away", 3.5), home_score=20, away_score=27) == "win"

    def test_away_favorite(self):
        # Auburn -3 on the road, wins by 7
        assert grade_pick(spread("away", -3), home_score=20, away_score=27) == "win"
        # ...wins by exactly 3
        assert grade_pick(spread("away", -3), home_score=20, away_score=23) == "push"

    def test_pick_em(self):
        assert grade_pick(spread("home", 0), 31, 24) == "win"
        assert grade_pick(spread("away", 0), 31, 24) == "loss"


class TestGradeTotal:
    # Georgia 31, Auburn 24: 55 points

    def test_over_wins(self):
        assert grade_pick(total("over", 54.5), 31, 24) == "win"

    def test_over_loses(self):
        assert grade_pick(total("over", 55.5), 31, 24) == "loss"

    def test_under_wins(self):
        assert grade_pick(total("under", 55.5), 31, 24) == "win"

    def test_under_loses(self):
        assert grade_pick(total("under", 54.5), 31, 24) == "loss"

    def test_landing_on_the_number_pushes_both_sides(self):
        assert grade_pick(total("over", 55), 31, 24) == "push"
        assert grade_pick(total("under", 55), 31, 24) == "push"


class TestGradeMoneyline:
    def test_home_team_wins(self):
        assert grade_pick(moneyline("home", -400), 31, 24) == "win"
        assert grade_pick(moneyline("away", 310), 31, 24) == "loss"

    def test_away_team_wins(self):
        assert grade_pick(moneyline("away", 310), home_score=20, away_score=27) == "win"
        assert grade_pick(moneyline("home", -400), home_score=20, away_score=27) == "loss"

    def test_tie_pushes(self):
        assert grade_pick(moneyline("home", -400), 24, 24) == "push"


class TestCannotGrade:
    def test_old_pick_without_side_or_line(self):
        old_pick = make_pick(selection_side=None, line=None)
        with pytest.raises(GradingError, match="no team side or no line"):
            grade_pick(old_pick, 31, 24)

    def test_unknown_bet_type(self):
        with pytest.raises(GradingError, match="unknown bet type"):
            grade_pick(make_pick(bet_type="team total"), 31, 24)


# ─── CLV against a single closing line ───────────────────────────────


class TestLineClv:
    def test_favorite_line_moves_our_way(self):
        # Took -3.5, closed -5: we laid 1.5 fewer points than the close
        assert calculate_line_clv(spread("home", -3.5), -5, -110) == 1.5

    def test_favorite_line_moves_against_us(self):
        assert calculate_line_clv(spread("home", -3.5), -2.5, -110) == -1.0

    def test_underdog_line_moves_our_way(self):
        # Took +10.5, closed +9.5: we got 1 more point than the close
        assert calculate_line_clv(spread("away", 10.5), 9.5, -110) == 1.0

    def test_underdog_line_moves_against_us(self):
        assert calculate_line_clv(spread("away", 10.5), 11.5, -110) == -1.0

    def test_spread_crossing_zero(self):
        # Took +1.5, closed -1 (became the favorite): 2.5 points of value
        assert calculate_line_clv(spread("away", 1.5), -1, -110) == 2.5

    def test_over_total_rises(self):
        assert calculate_line_clv(total("over", 47.5), 49, -110) == 1.5

    def test_over_total_falls(self):
        assert calculate_line_clv(total("over", 47.5), 46.5, -110) == -1.0

    def test_under_total_falls(self):
        assert calculate_line_clv(total("under", 47.5), 46, -110) == 1.5

    def test_under_total_rises(self):
        assert calculate_line_clv(total("under", 47.5), 48.5, -110) == -1.0

    def test_unchanged_line_is_zero(self):
        assert calculate_line_clv(spread("home", -3.5), -3.5, -120) == 0

    def test_moneyline_dog_shortens(self):
        # Took +150 (40.0%); closed +130 (43.48%): +3.48 percentage points
        clv = calculate_line_clv(moneyline("away", 150), None, 130)
        assert round(clv, 4) == 0.0348

    def test_moneyline_favorite_drifts(self):
        # Took -200 (66.67%); closed -150 (60.0%): -6.67 percentage points
        clv = calculate_line_clv(moneyline("home", -200), None, -150)
        assert round(clv, 4) == -0.0667


def test_probability_conversions_round_trip():
    for odds in (-400, -110, 100, 150, 310):
        assert round(probability_to_american(american_to_probability(odds))) == odds


# ─── Closing lines from a snapshot: same-book and consensus ──────────

BOOKS = ["fanduel", "draftkings", "betmgm", "williamhill_us", "fanatics"]


def closing_game(spreads: dict, totals: dict | None = None, moneylines: dict | None = None) -> dict:
    """
    Build a closing snapshot for Auburn @ Georgia.

    spreads:    {book: (georgia_line, georgia_price, auburn_price)}
    totals:     {book: (total, over_price, under_price)}
    moneylines: {book: (georgia_price, auburn_price)}
    """
    books = {}
    for key, (line, home_price, away_price) in spreads.items():
        books.setdefault(key, []).append({"key": "spreads", "outcomes": [
            {"name": "Georgia Bulldogs", "price": home_price, "point": line},
            {"name": "Auburn Tigers", "price": away_price, "point": -line},
        ]})
    for key, (line, over, under) in (totals or {}).items():
        books.setdefault(key, []).append({"key": "totals", "outcomes": [
            {"name": "Over", "price": over, "point": line},
            {"name": "Under", "price": under, "point": line},
        ]})
    for key, (home_price, away_price) in (moneylines or {}).items():
        books.setdefault(key, []).append({"key": "h2h", "outcomes": [
            {"name": "Georgia Bulldogs", "price": home_price},
            {"name": "Auburn Tigers", "price": away_price},
        ]})
    return {
        "id": "evt_georgia_auburn",
        "home_team": "Georgia Bulldogs",
        "away_team": "Auburn Tigers",
        "bookmakers": [{"key": k, "title": k, "markets": m} for k, m in books.items()],
    }


FIVE_BOOK_SPREADS = {
    "fanduel": (-9.5, -110, -110),
    "draftkings": (-9.5, -112, -108),
    "betmgm": (-9, -115, -105),
    "williamhill_us": (-10, -105, -115),
    "fanatics": (-9.5, -110, -110),
}


class TestFindClosingLines:
    def test_same_book_and_consensus_for_an_underdog_spread(self):
        # Took Auburn +10.5 at FanDuel. FanDuel closed +9.5; the five books
        # closed +9.5, +9.5, +9, +10, +9.5 -> median +9.5.
        pick = spread("away", 10.5)
        closing = find_closing_lines(pick, closing_game(FIVE_BOOK_SPREADS), BOOKS)

        assert closing.closing_line == 9.5
        assert closing.closing_odds == -110
        assert closing.clv_same_book == 1.0
        assert closing.consensus_closing_line == 9.5
        assert closing.clv_consensus == 1.0
        assert closing.books_used == sorted(BOOKS)
        assert closing.notes == []

    def test_same_book_and_consensus_can_differ(self):
        # Pick was made at Caesars, which closed +10 while the median was +9.5
        pick = spread("away", 10.5, bookmaker="Caesars", bookmaker_key="williamhill_us")
        closing = find_closing_lines(pick, closing_game(FIVE_BOOK_SPREADS), BOOKS)

        assert closing.clv_same_book == 0.5
        assert closing.clv_consensus == 1.0

    def test_median_of_an_even_number_of_books_is_the_midpoint(self):
        four = {k: v for k, v in FIVE_BOOK_SPREADS.items() if k != "fanduel"}
        four["betmgm"] = (-9, -115, -105)       # Auburn lines: +9.5, +9, +10, +9.5
        four["draftkings"] = (-8.5, -110, -110)  # -> +8.5, +9, +10, +9.5 -> median 9.25
        pick = spread("away", 10.5, bookmaker="Caesars", bookmaker_key="williamhill_us")
        closing = find_closing_lines(pick, closing_game(four), BOOKS)
        assert closing.consensus_closing_line == 9.25
        assert closing.clv_consensus == 1.25

    def test_pick_book_missing_leaves_same_book_blank_but_keeps_consensus(self):
        four = {k: v for k, v in FIVE_BOOK_SPREADS.items() if k != "fanduel"}
        pick = spread("away", 10.5)  # made at FanDuel, which has no closing line
        closing = find_closing_lines(pick, closing_game(four), BOOKS)

        assert closing.closing_line is None
        assert closing.closing_odds is None
        assert closing.clv_same_book is None
        assert closing.consensus_closing_line == 9.5
        assert closing.clv_consensus == 1.0
        assert closing.notes == ["FanDuel had no closing line, so same-book CLV is blank"]

    def test_books_outside_the_configured_five_are_ignored(self):
        spreads = dict(FIVE_BOOK_SPREADS, bovada=(-20, -110, -110))
        closing = find_closing_lines(spread("away", 10.5), closing_game(spreads), BOOKS)
        assert "bovada" not in closing.books_used
        assert closing.consensus_closing_line == 9.5

    def test_total(self):
        totals = {"fanduel": (49, -110, -110), "draftkings": (48.5, -110, -110), "betmgm": (49.5, -110, -110)}
        pick = total("over", 47.5)
        closing = find_closing_lines(pick, closing_game({}, totals=totals), BOOKS)
        assert closing.closing_line == 49
        assert closing.clv_same_book == 1.5
        assert closing.consensus_closing_line == 49
        assert closing.clv_consensus == 1.5

    def test_moneyline_uses_prices(self):
        # Took Auburn +310 at FanDuel (24.39%). FanDuel closed +280 (26.32%).
        mls = {"fanduel": (-360, 280), "draftkings": (-350, 275), "betmgm": (-375, 290)}
        pick = moneyline("away", 310)
        closing = find_closing_lines(pick, closing_game({}, moneylines=mls), BOOKS)

        assert closing.closing_line is None
        assert closing.closing_odds == 280
        assert closing.clv_same_book == 0.0193
        # Median of the three closing prices is FanDuel's +280
        assert closing.consensus_closing_odds == 280.0
        assert closing.clv_consensus == 0.0193

    def test_game_missing_from_snapshot(self):
        closing = find_closing_lines(spread("away", 10.5), None, BOOKS)
        assert closing.clv_same_book is None and closing.clv_consensus is None
        assert closing.notes == ["game not found in the closing odds snapshot"]

    def test_no_book_has_the_market(self):
        closing = find_closing_lines(total("over", 47.5), closing_game(FIVE_BOOK_SPREADS), BOOKS)
        assert closing.clv_same_book is None and closing.clv_consensus is None
        assert len(closing.notes) == 2


def test_format_clv():
    assert format_clv(spread("away", 10.5), 1.0) == "+1 pts"
    assert format_clv(total("over", 47.5), -1.5) == "-1.5 pts"
    assert format_clv(moneyline("away", 310), 0.0193) == "+1.9%"
    assert format_clv(spread("away", 10.5), None) == "n/a"
