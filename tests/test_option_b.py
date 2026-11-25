"""Tests for the Option B test arm: Pinnacle's current prices in its prompt only. No API calls are made."""

from datetime import datetime, timezone
from pathlib import Path

from src import option_b as ob
from src.arms import ARMS, OPTION_B, SELF_IMPROVING
from src.self_improving import prompts as P
from src.self_improving.weekly import SIPaths

HOME, AWAY = "Iowa Hawkeyes", "Illinois Fighting Illini"
AS_OF = datetime(2026, 11, 25, 4, 30, tzinfo=timezone.utc)          # Tue Nov 24, 11:30 PM ET


def game(with_pinnacle=True):
    pinnacle = {"key": "pinnacle", "markets": [
        {"key": "spreads", "outcomes": [{"name": HOME, "point": -8.5, "price": -108},
                                        {"name": AWAY, "point": 8.5, "price": -108}]},
        {"key": "totals", "outcomes": [{"name": "Over", "point": 44.5, "price": -112},
                                       {"name": "Under", "point": 44.5, "price": -104}]},
        {"key": "h2h", "outcomes": [{"name": HOME, "price": -320}, {"name": AWAY, "price": 265}]}]}
    fanduel = {"key": "fanduel", "markets": [{"key": "spreads", "outcomes": [
        {"name": HOME, "point": -7.5, "price": -110}, {"name": AWAY, "point": 7.5, "price": -110}]}]}
    return {"id": "g1", "home_team": HOME, "away_team": AWAY,
            "bookmakers": [fanduel] + ([pinnacle] if with_pinnacle else [])}


def prompt(pinnacle_table=None):
    return P.build_si_prompt(away_team=AWAY, home_team=HOME, week=13, season=2026, kickoff="Sat Nov 28, 3:30 PM ET",
                             odds_table="ODDS", line_movement="MOVES", data_pack="PACK", pack_time="now", fbs_count=138,
                             lessons="LESSONS", case_cards="CARDS", pinnacle_table=pinnacle_table)


def test_pinnacle_table_shows_main_lines_and_vig_adjusted_chances():
    text = ob.pinnacle_table(game(), AS_OF)
    assert "as of Tue Nov 24, 11:30 PM ET" in text
    assert f"- Spread: {HOME} -8.5 (-108) / {AWAY} +8.5 (-108); vig-adjusted chance 50.0% / 50.0%" in text
    assert "- Total: Over 44.5 (-112) / Under 44.5 (-104); vig-adjusted chance 50.9% / 49.1%" in text
    assert f"- Moneyline: {HOME} -320 / {AWAY} +265;" in text
    assert "fair" not in text.lower() and "fanduel" not in text.lower() and "-110" not in text
    assert "no price for this game" in ob.pinnacle_table(game(with_pinnacle=False))


def test_the_section_is_in_the_option_b_prompt_only():
    plain, with_b = prompt(), prompt(ob.pinnacle_table(game(), AS_OF))
    assert "Pinnacle's Current Prices" not in plain and "Pinnacle" not in plain.split("## Data Pack")[0]
    assert "## Pinnacle's Current Prices" in with_b
    assert with_b.index("## Current Odds") < with_b.index("## Pinnacle's Current Prices") < with_b.index("## Line Movement")
    # Taking the section out leaves exactly the Self-Improving prompt
    section = P.OPTION_B_SECTION.format(pinnacle_table=ob.pinnacle_table(game(), AS_OF).strip())
    assert with_b.replace(section, "") == plain


def test_the_self_improving_tags_are_unchanged_and_option_b_has_its_own():
    assert P.si_prompt_version("main") == "si-deep-dive-05938496"
    assert P.si_prompt_version("rerun") == "si-deep-dive-070b224a-rerun"
    assert P.si_prompt_version("main", "option_b").endswith("-optionb")
    assert P.si_prompt_version("rerun", "option_b").endswith("-rerun-optionb")
    assert P.si_prompt_version("main", "option_b") != P.si_prompt_version("main")


def test_the_section_warns_against_over_indexing_and_never_calls_it_fair():
    text = " ".join(P.OPTION_B_SECTION.split())
    assert "is a price difference, not an edge" in text
    assert "not a fair price and not the closing price" in text
    assert "never copy Pinnacle's chance into them" in text
    assert "Pinnacle disagreeing with you is not by itself a reason to pass" in text
    assert "Treat it as part of the market" in text and "Don't adjust for it a second time" in text
    assert "say how your fair line compares" not in text      # worked out afterwards, never asked of the analyst


def test_the_arm_has_its_own_folder_and_only_it_gets_pinnacle():
    assert OPTION_B.data_dir.name == "option_b" and OPTION_B.data_dir != SELF_IMPROVING.data_dir
    assert "option_b" in ARMS
    si, b = SIPaths(root=SELF_IMPROVING.data_dir), SIPaths(root=OPTION_B.data_dir, pinnacle={"g1": "x"})
    assert si.pinnacle is None and si.variant == "" and b.variant == "option_b"
    assert b.lessons_dir == si.lessons_dir                      # the Self-Improving arm's lessons, read only


def test_deep_dive_modules_still_never_read_the_line_path_or_option_b():
    root = Path(__file__).parent.parent / "src"
    for module in sorted((root / "self_improving").glob("*.py")):
        text = module.read_text()
        assert "line_path" not in text and "option_b import" not in text, module.name
