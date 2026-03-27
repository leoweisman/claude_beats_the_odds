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
