"""
Tests for grading picks from final scores and for closing line value.

This math decides every result and CLV number in the project, so each
rule gets its own test with numbers that are easy to check by hand.
"""

import pytest

from src.grading import (
    GradingError,
    american_to_decimal,
    american_to_probability,
    calculate_line_clv,
    calculate_price_clv,
    find_closing_lines,
    find_closing_prices,
    format_clv,
    format_clv_pct,
    grade_pick,
    needs_alternate_lines,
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


# ─── CLV % (price vs. the closing price at the same line) ────────────


def alternate_game(spreads: dict | None = None, totals: dict | None = None) -> dict:
    """
    Build an alternate-lines closing snapshot for Auburn @ Georgia.

    spreads: {book: [(auburn_line, auburn_price), ...]}
    totals:  {book: [(total, over_price), ...]}
    """
    books = {}
    for key, rows in (spreads or {}).items():
        books.setdefault(key, []).append({"key": "alternate_spreads", "outcomes": [
            {"name": "Auburn Tigers", "price": price, "point": line} for line, price in rows
        ]})
    for key, rows in (totals or {}).items():
        books.setdefault(key, []).append({"key": "alternate_totals", "outcomes": [
            {"name": "Over", "price": price, "point": line} for line, price in rows
        ]})
    return {
        "id": "evt_georgia_auburn",
        "home_team": "Georgia Bulldogs",
        "away_team": "Auburn Tigers",
        "bookmakers": [{"key": k, "title": k, "markets": m} for k, m in books.items()],
    }


def test_american_to_decimal():
    assert american_to_decimal(-110) == pytest.approx(1.90909, abs=1e-5)
    assert american_to_decimal(150) == 2.5
    assert american_to_decimal(100) == 2.0
    assert american_to_decimal(-200) == 1.5


class TestCalculatePriceClv:
    def test_better_price_than_the_close_is_positive(self):
        # -110 pays 1.909; the close of -145 pays 1.690 -> 1.909 / 1.690 - 1 = +13.0%
        assert calculate_price_clv(-110, -145) == pytest.approx(0.1299, abs=1e-4)

    def test_worse_price_than_the_close_is_negative(self):
        # -110 (1.909) vs +100 (2.0) -> -4.5%
        assert calculate_price_clv(-110, 100) == pytest.approx(-0.0455, abs=1e-4)

    def test_same_price_is_zero(self):
        assert calculate_price_clv(-110, -110) == 0.0

    def test_underdog_prices(self):
        # +310 (4.1) vs a close of +280 (3.8) -> +7.9%
        assert calculate_price_clv(310, 280) == pytest.approx(0.0789, abs=1e-4)


class TestFindClosingPrices:
    def test_line_unchanged_uses_main_market_prices(self):
        # Took Auburn +9.5 -110 at FanDuel. On the main market, FanDuel (-110),
        # DraftKings (-108) and Fanatics (-110) closed on +9.5; BetMGM (+9) and
        # Caesars (+10) were on other numbers, so they don't count.
        pick = spread("away", 9.5)
        closing = find_closing_prices(pick, [closing_game(FIVE_BOOK_SPREADS)], BOOKS)

        assert closing.same_book_price == -110
        assert closing.clv_pct_same_book == 0.0
        assert closing.books_used == ["draftkings", "fanatics", "fanduel"]
        assert closing.consensus_price == -110.0      # median of -110, -108, -110
        assert closing.clv_pct_consensus == 0.0
        assert closing.notes == []

    def test_line_moved_uses_alternate_lines(self):
        # Took Auburn +10.5 -110 at FanDuel; the main line closed +9.5, so +10.5
        # is an alternate line at the close: FanDuel -130, DraftKings -125, BetMGM -128.
        alts = alternate_game(spreads={
            "fanduel": [(9.5, -110), (10.5, -130), (11.5, -150)],
            "draftkings": [(10.5, -125)],
            "betmgm": [(10.5, -128)],
        })
        pick = spread("away", 10.5)
        closing = find_closing_prices(pick, [closing_game(FIVE_BOOK_SPREADS), alts], BOOKS)

        assert closing.same_book_price == -130
        # 1.909 / 1.769 - 1 = +7.9%
        assert closing.clv_pct_same_book == pytest.approx(0.0791, abs=1e-4)
        assert closing.books_used == ["betmgm", "draftkings", "fanduel"]
        assert closing.consensus_price == -128.0     # median of -125, -128, -130
        # 1.909 x 0.5614 - 1 = +7.2%
        assert closing.clv_pct_consensus == pytest.approx(0.0718, abs=1e-4)

    def test_main_line_missing_from_a_books_alternates_is_still_found(self):
        # DraftKings leaves its main line out of its alternate lines. Took
        # Over 56.5 -108 at BetMGM; DraftKings' MAIN total closed 56.5 (-105).
        main = closing_game({}, totals={"draftkings": (56.5, -105, -115), "betmgm": (55.5, -120, -110)})
        alts = alternate_game(totals={
            "draftkings": [(55.5, -121), (57.5, -103)],   # no 56.5 here
            "betmgm": [(56.5, -102)],
        })
        pick = total("over", 56.5, odds=-108, bookmaker="BetMGM", bookmaker_key="betmgm")
        closing = find_closing_prices(pick, [main, alts], BOOKS)

        assert closing.same_book_price == -102
        assert closing.books_used == ["betmgm", "draftkings"]
        assert closing.clv_pct_same_book == pytest.approx(calculate_price_clv(-108, -102), abs=1e-4)

    def test_moneyline(self):
        main = closing_game({}, moneylines={"fanduel": (-380, 280), "draftkings": (-400, 290)})
        closing = find_closing_prices(moneyline("away", 310), [main], BOOKS)

        assert closing.same_book_price == 280
        assert closing.clv_pct_same_book == pytest.approx(0.0789, abs=1e-4)
        assert closing.books_used == ["draftkings", "fanduel"]

    def test_pick_book_without_the_line_leaves_same_book_blank(self):
        alts = alternate_game(spreads={"draftkings": [(10.5, -125)]})
        closing = find_closing_prices(spread("away", 10.5), [closing_game(FIVE_BOOK_SPREADS), alts], BOOKS)

        assert closing.same_book_price is None and closing.clv_pct_same_book is None
        assert closing.books_used == ["draftkings"]
        assert "FanDuel had no closing price" in closing.notes[0]

    def test_nobody_offers_the_line(self):
        closing = find_closing_prices(spread("away", 14.5), [closing_game(FIVE_BOOK_SPREADS), None], BOOKS)
        assert closing.clv_pct_same_book is None and closing.clv_pct_consensus is None
        assert len(closing.notes) == 2

    def test_unconfigured_books_are_ignored(self):
        alts = alternate_game(spreads={"bovada": [(10.5, -200)], "fanduel": [(10.5, -130)]})
        closing = find_closing_prices(spread("away", 10.5), [alts], BOOKS)
        assert closing.books_used == ["fanduel"]


class TestNeedsAlternateLines:
    def test_not_needed_when_every_book_closed_on_the_pick_line(self):
        same = {k: (-9.5, -110, -110) for k in BOOKS}
        assert needs_alternate_lines(spread("away", 9.5), closing_game(same), BOOKS) is False

    def test_needed_when_any_book_closed_on_another_number(self):
        # BetMGM closed +9 and Caesars +10
        assert needs_alternate_lines(spread("away", 9.5), closing_game(FIVE_BOOK_SPREADS), BOOKS) is True

    def test_needed_for_a_total_whose_line_moved(self):
        main = closing_game({}, totals={"fanduel": (55.5, -115, -105)})
        assert needs_alternate_lines(total("over", 56.5), main, BOOKS) is True

    def test_never_needed_for_a_moneyline(self):
        main = closing_game({}, moneylines={"fanduel": (-380, 280)})
        assert needs_alternate_lines(moneyline("away", 310), main, BOOKS) is False

    def test_not_needed_without_a_main_snapshot(self):
        assert needs_alternate_lines(spread("away", 9.5), None, BOOKS) is False


def test_format_clv_pct():
    assert format_clv_pct(0.1299) == "+13.0%"
    assert format_clv_pct(-0.0455) == "-4.5%"
    assert format_clv_pct(0.0) == "+0.0%"
    assert format_clv_pct(None) == "n/a"


class TestPinnacleBenchmark:
    """Pinnacle's closing price with its margin removed (a yardstick only, never a pick book)."""

    def test_fair_price_clv_on_the_main_line(self):
        from src.grading import find_benchmark_price
        # Took Auburn +9.5 at -110; Pinnacle closed Georgia -9.5 -104 / Auburn +9.5 -106
        game = closing_game({"pinnacle": (-9.5, -104, -106)})
        result = find_benchmark_price(spread("away", 9.5, odds=-110), [game])
        assert (result.price, result.other_price) == (-106, -104)
        fair = (106 / 206) / (106 / 206 + 104 / 204)
        assert result.fair_probability == pytest.approx(fair, abs=1e-4)
        assert result.clv_pct == pytest.approx((1 + 100 / 110) * fair - 1, abs=1e-4)   # about -2.5%
        assert result.clv_pct_plain == pytest.approx((1 + 100 / 110) / (1 + 100 / 106) - 1, abs=1e-4)

    def test_unmoved_coin_flip_line_is_minus_four_and_a_half_percent(self):
        from src.grading import find_benchmark_price
        game = closing_game({"pinnacle": (-9.5, -105, -105)})
        assert find_benchmark_price(spread("away", 9.5, odds=-110), [game]).clv_pct == pytest.approx(-0.0455, abs=1e-4)

    def test_alternate_line_with_both_sides(self):
        from src.grading import find_benchmark_price
        main = closing_game({"pinnacle": (-9.5, -105, -105)})
        alts = {"id": "evt_georgia_auburn", "home_team": "Georgia Bulldogs", "away_team": "Auburn Tigers",
                "bookmakers": [{"key": "pinnacle", "markets": [{"key": "alternate_spreads", "outcomes": [
                    {"name": "Auburn Tigers", "price": -122, "point": 10.5},
                    {"name": "Georgia Bulldogs", "price": 102, "point": -10.5}]}]}]}
        result = find_benchmark_price(spread("away", 10.5, odds=-110), [main, alts])
        assert (result.price, result.other_price) == (-122, 102)
        assert result.clv_pct > 0      # +10.5 -110 beat a fair price of about -117

    def test_totals_and_moneylines(self):
        from src.grading import find_benchmark_price
        game = closing_game({}, totals={"pinnacle": (51.5, -108, -102)}, moneylines={"pinnacle": (-400, 320)})
        under = find_benchmark_price(total("under", 51.5, odds=-105), [game])
        assert (under.price, under.other_price) == (-102, -108)
        ml = find_benchmark_price(moneyline("away", 340), [game])
        assert (ml.price, ml.other_price) == (320, -400)

    def test_nm_when_pinnacle_has_no_price_at_our_line_or_only_one_side(self):
        from src.grading import find_benchmark_price
        game = closing_game({"pinnacle": (-9.5, -105, -105), "fanduel": (-10.5, -110, -110)})
        result = find_benchmark_price(spread("away", 10.5), [game])
        assert result.clv_pct is None and "no closing price" in result.note
        one_side = {"id": "evt_georgia_auburn", "home_team": "Georgia Bulldogs", "away_team": "Auburn Tigers",
                    "bookmakers": [{"key": "pinnacle", "markets": [{"key": "alternate_spreads", "outcomes": [
                        {"name": "Auburn Tigers", "price": -122, "point": 10.5}]}]}]}
        result = find_benchmark_price(spread("away", 10.5), [game, one_side])
        assert result.clv_pct is None and "only one side" in result.note

    def test_pinnacle_never_counts_toward_our_books(self):
        # Our CLV % and consensus use only our books, even when Pinnacle is in the snapshot
        game = closing_game({**FIVE_BOOK_SPREADS, "pinnacle": (-12.5, -105, -105)})
        prices = find_closing_prices(spread("away", 9.5), [game], BOOKS)
        assert "pinnacle" not in prices.books_used
        closing = find_closing_lines(spread("away", 10.5), game, BOOKS)
        assert closing.consensus_closing_line == 9.5


def test_pinnacle_is_never_a_pick_book_and_fits_in_one_request():
    """Pinnacle (not available in NY) must stay out of the pick books, and our books plus
    Pinnacle must stay within 10 named books, or the closing requests fall back to a region
    that doesn't include it."""
    from pathlib import Path

    import yaml

    from src.grading import BENCHMARK_BOOK
    books = yaml.safe_load((Path(__file__).parent.parent / "config" / "config.example.yaml").read_text())["odds_api"]["bookmakers"]
    assert BENCHMARK_BOOK not in books
    assert len(books) + 1 <= 10
