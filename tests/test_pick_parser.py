"""Tests for the structured pick output parser."""

from src.pick_parser import parse_analysis_output


SAMPLE_OUTPUT = """
Here is my analysis of the game.

---
GAME: Illinois Fighting Illini vs. Houston Cougars
BET_TYPE: spread
SELECTION: Illinois +2.5
BOOK: BetMGM
ODDS: -105
CONFIDENCE: high
UNITS: 1.0
KEY_FACTORS:
- Illinois shoots 38% from three
- Houston vulnerable on perimeter
- Neutral floor negates home court
PRIMARY_RISK: Houston's interior defense smothers Illinois drives
SOURCES: kenpom.com, espn.com/mens-college-basketball
REASONING: Illinois brings a dynamic perimeter attack that matches up well against Houston.
---

I also like the under here.

---
GAME: Illinois Fighting Illini vs. Houston Cougars
BET_TYPE: total
SELECTION: Under 139.5
BOOK: FanDuel
ODDS: -102
CONFIDENCE: medium
UNITS: 0.5
KEY_FACTORS:
- Both teams top-25 defensive efficiency
- Houston averages 64 possessions per game
- Tournament games trend slower
PRIMARY_RISK: If Illinois pushes pace successfully, could go over
SOURCES: kenpom.com
REASONING: Both defenses are elite and Houston controls tempo.
---

---
GAME: St. John's Red Storm vs. Duke Blue Devils
BET_TYPE: spread
PASS: Duke -6.5 looks right. No edge found on either side.
---

---
GAME: St. John's Red Storm vs. Duke Blue Devils
BET_TYPE: total
PASS: Total of 141.5 is fair given both teams' profiles.
---
"""


def test_parses_picks_and_passes():
    picks, passes = parse_analysis_output(SAMPLE_OUTPUT, sport="ncaab", week=0, season=2026)
    assert len(picks) == 2
    assert len(passes) == 2


def test_pick_fields_correct():
    picks, _ = parse_analysis_output(SAMPLE_OUTPUT, sport="ncaab", week=0, season=2026)

    spread_pick = picks[0]
    assert spread_pick.selection == "Illinois +2.5"
    assert spread_pick.odds == -105
    assert spread_pick.bookmaker == "BetMGM"
    assert spread_pick.unit_size == 1.0
    assert spread_pick.confidence == "high"
    assert spread_pick.bet_type == "spread"
    assert spread_pick.sport == "ncaab"
    assert spread_pick.home_team == "Houston Cougars"
    assert spread_pick.away_team == "Illinois Fighting Illini"
    assert len(spread_pick.key_factors) == 3
    assert "kenpom.com" in spread_pick.data_sources

    total_pick = picks[1]
    assert total_pick.selection == "Under 139.5"
    assert total_pick.odds == -102
    assert total_pick.bookmaker == "FanDuel"
    assert total_pick.unit_size == 0.5
    assert total_pick.confidence == "medium"


def test_pass_fields_correct():
    _, passes = parse_analysis_output(SAMPLE_OUTPUT, sport="ncaab", week=0, season=2026)

    assert passes[0]["game"] == "St. John's Red Storm vs. Duke Blue Devils"
    assert passes[0]["bet_type"] == "spread"
    assert "No edge" in passes[0]["reason"]

    assert passes[1]["bet_type"] == "total"


def test_empty_input():
    picks, passes = parse_analysis_output("No structured output here.")
    assert len(picks) == 0
    assert len(passes) == 0


def test_handles_unicode_minus():
    text = """
---
GAME: Team A vs. Team B
BET_TYPE: spread
SELECTION: Team A +3
BOOK: DraftKings
ODDS: \u2212110
CONFIDENCE: low
UNITS: 0.25
KEY_FACTORS:
- some factor
PRIMARY_RISK: could lose
SOURCES: espn.com
REASONING: Analysis here.
---
"""
    picks, _ = parse_analysis_output(text)
    assert len(picks) == 1
    assert picks[0].odds == -110


def test_caps_unit_size_at_two():
    text = """
---
GAME: Team A vs. Team B
BET_TYPE: moneyline
SELECTION: Team A ML
BOOK: FanDuel
ODDS: +150
CONFIDENCE: max
UNITS: 5.0
KEY_FACTORS:
- big edge
PRIMARY_RISK: upset
SOURCES: espn.com
REASONING: Huge value.
---
"""
    picks, _ = parse_analysis_output(text)
    assert picks[0].unit_size == 2.0


# ─── Parsing against real odds data ──────────────────────────────────
#
# When the session's odds data is passed in, each pick is tied to the
# real game and checked against what the book was actually offering.

from datetime import datetime, timezone

from src.pick_parser import parse_analysis


def _book(key, title, home_spread, home_price, away_price, total, over, under, home_ml, away_ml,
          home="Georgia Bulldogs", away="Auburn Tigers"):
    """Build one bookmaker's odds for a test game (Auburn @ Georgia by default)."""
    return {
        "key": key,
        "title": title,
        "markets": [
            {"key": "spreads", "outcomes": [
                {"name": home, "price": home_price, "point": home_spread},
                {"name": away, "price": away_price, "point": -home_spread},
            ]},
            {"key": "totals", "outcomes": [
                {"name": "Over", "price": over, "point": total},
                {"name": "Under", "price": under, "point": total},
            ]},
            {"key": "h2h", "outcomes": [
                {"name": home, "price": home_ml},
                {"name": away, "price": away_ml},
            ]},
        ],
    }


GAMES = [
    {
        "id": "evt_auburn_georgia",
        "commence_time": "2026-10-03T19:30:00Z",
        "home_team": "Georgia Bulldogs",
        "away_team": "Auburn Tigers",
        "bookmakers": [
            _book("fanduel", "FanDuel", -10.5, -110, -110, 47.5, -105, -115, -400, 310),
            _book("williamhill_us", "Caesars", -10.0, -115, -105, 48.0, -110, -110, -410, 320),
        ],
    },
    {
        "id": "evt_gt_clemson",
        "commence_time": "2026-10-03T23:00:00Z",
        "home_team": "Clemson Tigers",
        "away_team": "Georgia Tech Yellow Jackets",
        "bookmakers": [
            _book("fanduel", "FanDuel", -3.5, -110, -110, 55.5, -110, -110, -170, 145,
                  home="Clemson Tigers", away="Georgia Tech Yellow Jackets"),
        ],
    },
]


def _block(game="Auburn Tigers at Georgia Bulldogs", bet_type="spread",
           selection="Auburn Tigers +10.5", book="FanDuel", odds="-110", play_to="-115"):
    """Build one structured pick block."""
    play_to_line = f"PLAY_TO: {play_to}\n" if play_to is not None else ""
    return f"""
---
GAME: {game}
BET_TYPE: {bet_type}
SELECTION: {selection}
BOOK: {book}
ODDS: {odds}
{play_to_line}CONFIDENCE: medium
UNITS: 0.5
KEY_FACTORS:
- a factor
PRIMARY_RISK: a risk
SOURCES: espn.com
REASONING: Some reasoning.
---
"""


def _parse(text):
    return parse_analysis(text, sport="ncaaf", week=5, season=2026, games=GAMES,
                          model_version="claude-test-model")


class TestMatchingToGames:
    def test_pick_gets_real_game_id_kickoff_and_canonical_names(self):
        result = _parse(_block())
        assert result.errors == []
        pick = result.picks[0]
        assert pick.game_id == "evt_auburn_georgia"
        assert pick.commence_time == datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc)
        assert pick.home_team == "Georgia Bulldogs"
        assert pick.away_team == "Auburn Tigers"
        assert pick.model_version == "claude-test-model"

    def test_short_names_and_reversed_order_still_match(self):
        result = _parse(_block(game="Georgia vs. Auburn", selection="Auburn +10.5"))
        assert result.errors == []
        pick = result.picks[0]
        # Home/away come from the odds data, not from the order written
        assert pick.home_team == "Georgia Bulldogs"
        assert pick.selection_side == "away"

    def test_georgia_is_not_confused_with_georgia_tech(self):
        result = _parse(_block(game="Georgia Tech at Clemson", selection="Clemson -3.5"))
        assert result.errors == []
        assert result.picks[0].game_id == "evt_gt_clemson"
        assert result.picks[0].selection_side == "home"

    def test_unknown_game_is_rejected(self):
        result = _parse(_block(game="Alabama at LSU", selection="LSU -3.5"))
        assert result.picks == []
        assert "does not match" in result.errors[0]

    def test_pass_gets_game_id(self):
        text = "\n---\nGAME: Auburn at Georgia\nBET_TYPE: total\nPASS: Fair number.\n---\n"
        result = _parse(text)
        assert result.passes[0]["game_id"] == "evt_auburn_georgia"


class TestSideAndLine:
    def test_spread_favorite(self):
        pick = _parse(_block(selection="Georgia Bulldogs -10.5")).picks[0]
        assert (pick.selection_side, pick.line) == ("home", -10.5)

    def test_spread_underdog(self):
        pick = _parse(_block()).picks[0]
        assert (pick.selection_side, pick.line) == ("away", 10.5)

    def test_total(self):
        pick = _parse(_block(bet_type="total", selection="Under 47.5", odds="-115")).picks[0]
        assert (pick.selection_side, pick.line) == ("under", 47.5)

    def test_moneyline(self):
        pick = _parse(_block(bet_type="moneyline", selection="Auburn Tigers ML", odds="+310")).picks[0]
        assert (pick.selection_side, pick.line, pick.odds) == ("away", None, 310)

    def test_caesars_is_matched_by_display_name(self):
        pick = _parse(_block(selection="Auburn +10", book="Caesars", odds="-105")).picks[0]
        assert pick.bookmaker == "Caesars"
        assert pick.bookmaker_key == "williamhill_us"
        assert pick.line == 10.0


class TestOddsChecks:
    """A pick must be at a line and price the book was really offering."""

    def test_wrong_price_is_rejected(self):
        result = _parse(_block(odds="-105"))
        assert result.picks == []
        assert "FanDuel is offering Auburn Tigers +10.5 (-110)" in result.errors[0]

    def test_wrong_line_is_rejected(self):
        result = _parse(_block(selection="Auburn Tigers +11.5"))
        assert result.picks == []
        assert "not Auburn Tigers +11.5 (-110)" in result.errors[0]

    def test_line_from_a_different_book_is_rejected(self):
        # +10 (-105) is the Caesars number, not FanDuel's
        result = _parse(_block(selection="Auburn Tigers +10", odds="-105"))
        assert result.picks == []

    def test_book_without_odds_is_rejected(self):
        result = _parse(_block(book="DraftKings"))
        assert result.picks == []
        assert "has no odds for this game" in result.errors[0]

    def test_bad_bet_type_is_rejected(self):
        result = _parse(_block(bet_type="team total"))
        assert result.picks == []
        assert "BET_TYPE" in result.errors[0]

    def test_one_bad_pick_does_not_block_the_good_ones(self):
        text = _block() + _block(bet_type="total", selection="Over 99.5")
        result = _parse(text)
        assert len(result.picks) == 1
        assert len(result.errors) == 1


def test_without_odds_data_side_and_line_are_still_filled_in():
    picks, _ = parse_analysis_output(SAMPLE_OUTPUT, sport="ncaab", week=0, season=2026)
    assert (picks[0].selection_side, picks[0].line) == ("away", 2.5)
    assert (picks[1].selection_side, picks[1].line) == ("under", 139.5)
    assert picks[0].game_id.startswith("manual_")


class TestPlayTo:
    def test_play_to_is_recorded(self):
        result = _parse(_block(play_to="-117"))
        assert result.picks[0].play_to_odds == -117 and result.errors == []

    def test_play_to_equal_to_the_price_is_fine(self):
        assert _parse(_block(play_to="-110")).picks[0].play_to_odds == -110

    def test_underdog_prices(self):
        # Taking +310: playing to +280 is a worse price, so it's fine
        result = _parse(_block(bet_type="moneyline", selection="Auburn Tigers ML", odds="+310", play_to="+280"))
        assert result.picks[0].play_to_odds == 280

    def test_play_to_better_than_the_price_rejects_the_pick(self):
        result = _parse(_block(play_to="-105"))
        assert result.picks == []
        assert "PLAY_TO -105 is a better price than the -110 on offer" in result.errors[0]
        result = _parse(_block(bet_type="moneyline", selection="Auburn Tigers ML", odds="+310", play_to="+350"))
        assert result.picks == [] and "better price" in result.errors[0]

    def test_missing_or_unreadable_play_to_leaves_it_blank(self):
        assert _parse(_block(play_to=None)).picks[0].play_to_odds is None
        assert _parse(_block(play_to="whatever")).picks[0].play_to_odds is None
        assert _parse(_block(play_to="-50")).picks[0].play_to_odds is None    # not real American odds

    def test_even_money_and_unicode_minus(self):
        result = _parse(_block(bet_type="moneyline", selection="Auburn Tigers ML", odds="+310", play_to="even"))
        assert result.picks[0].play_to_odds == 100
        assert _parse(_block(play_to="−112")).picks[0].play_to_odds == -112


DEFER_BLOCK = """
---
GAME: Auburn Tigers at Georgia Bulldogs
BET_TYPE: total
DEFER: Will Georgia QB X play? He was limited Monday.
WAITING_FOR: Wednesday's practice report
PICK_IF: If X sits: Under 47.5, play to -115; if he plays, pass
---
"""


def test_deferral_is_read_with_its_reason_and_condition():
    result = _parse(_block() + DEFER_BLOCK)
    assert len(result.picks) == 1 and result.passes == [] and result.errors == []
    assert result.deferrals == [{
        "game": "Auburn Tigers at Georgia Bulldogs", "bet_type": "total",
        "reason": "Will Georgia QB X play? He was limited Monday.",
        "waiting_for": "Wednesday's practice report",
        "pick_if": "If X sits: Under 47.5, play to -115; if he plays, pass",
        "game_id": "evt_auburn_georgia",
    }]
