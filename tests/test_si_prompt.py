"""Tests for the Self-Improving prompt, its version tag, and its extra output pieces."""

from src.analysis_prompts import CFB_DEFER_SECTION
from src.game_context import deep_dive_prompt_version
from src.self_improving.prompts import SI_DEEP_DIVE, build_si_prompt, si_prompt_version
from src.self_improving.records import (
    MarketRead,
    get_game_extras,
    get_pick_extras,
    parse_market_read,
    parse_pattern_checks,
    save_game_extras,
    save_pick_extras,
)


def build(**kw):
    args = dict(away_team="Georgia Bulldogs", home_team="Alabama Crimson Tide", week=6, season=2026,
                kickoff="Sat Oct 10, 7:30 PM ET", odds_table="ODDS-TABLE", line_movement="MOVEMENT-TABLE",
                data_pack="PACK-TEXT {not a placeholder}", pack_time="Tue Oct 06 11:00 PM ET", fbs_count=138,
                lessons="LESSONS-TEXT", case_cards="CARDS-TEXT")
    args.update(kw)
    return build_si_prompt(**args)


def test_everything_supplied_appears_in_the_prompt():
    prompt = build(away_rank="#1", home_rank="#6")
    for piece in ("ODDS-TABLE", "MOVEMENT-TABLE", "PACK-TEXT {not a placeholder}", "LESSONS-TEXT", "CARDS-TEXT",
                  "#1 Georgia Bulldogs at #6 Alabama Crimson Tide", "out of 138 FBS teams", "up to 15 lookups"):
        assert piece in prompt


def test_order_of_sections():
    prompt = build()
    order = ["## Current Odds", "## Line Movement", "## Data Pack", "## How To Form Your View",
             "## Lessons From Past Reviews", "## Case Cards", "## Output Format", "## Important Reminders"]
    positions = [prompt.index(heading) for heading in order]
    assert positions == sorted(positions)


def test_deferral_only_in_the_tuesday_run():
    from src.self_improving.prompts import SI_DEFER_SECTION
    assert "DEFER:" not in build()
    text = build(allow_defer=True, latest_rerun="Sat Oct 10, 2:00 PM ET")
    assert SI_DEFER_SECTION.format(away_team="Georgia Bulldogs", home_team="Alabama Crimson Tide",
                                   latest_rerun="Sat Oct 10, 2:00 PM ET") in text
    # From Week 10, 2026 the analyst chooses the re-run time; the Control's section is unchanged
    assert "RERUN_AT:" in text and "later than Sat Oct 10, 2:00 PM ET (90 minutes before kickoff)" in text
    assert "RERUN_AT" not in CFB_DEFER_SECTION
    assert si_prompt_version("rerun").endswith("-rerun")


def test_version_tag_is_separate_from_the_controls():
    assert si_prompt_version("main").startswith("si-deep-dive-")
    assert si_prompt_version("followup").endswith("-followup")
    assert si_prompt_version("main") != deep_dive_prompt_version("main")
    assert "PATTERN_CHECK" in SI_DEEP_DIVE and "MARKET_READ" in SI_DEEP_DIVE


def test_market_read_is_parsed():
    text = ("Some analysis.\n\nMARKET_READ\nIMPLIED_SCORE: Alabama 27.6, Georgia 29.4\n"
            "MOVEMENT: Total up a point since Sunday.\nLIKELY_REASON: Weather cleared.\nEND_MARKET_READ\n\nFAIR_LINE\n...")
    read = parse_market_read(text)
    assert read == MarketRead("Alabama 27.6, Georgia 29.4", "Total up a point since Sunday.", "Weather cleared.")
    assert parse_market_read("no block here") is None


def test_pattern_check_is_read_per_pick_even_across_lines():
    text = ("---\nGAME: Georgia Bulldogs at Alabama Crimson Tide\nBET_TYPE: spread\nSELECTION: Georgia Bulldogs -1.5\n"
            "PRIMARY_RISK: x\nPATTERN_CHECK: Lesson 3 — the off-market number\nlags the move toward Georgia.\n"
            "SOURCES: a\nREASONING: b\n---\n"
            "GAME: Georgia Bulldogs at Alabama Crimson Tide\nBET_TYPE: total\nPASS: no edge\n---\n")
    checks = parse_pattern_checks(text)
    assert checks == {("spread", "Georgia Bulldogs -1.5"): "Lesson 3 — the off-market number lags the move toward Georgia."}


def test_extras_are_stored_once(tmp_path):
    db = tmp_path / "si.db"
    save_game_extras("g1", 2026, 6, "standard", MarketRead("a", "b", "c"), "pack.md", "lessons-v1", 4, "t", db)
    save_game_extras("g1", 2026, 6, "standard", MarketRead("x", "y", "z"), "pack.md", "lessons-v1", 9, "t", db)
    rows = get_game_extras(2026, 6, db)
    assert len(rows) == 1 and rows[0]["market_movement"] == "b" and rows[0]["cfbd_lookups"] == 4
    save_pick_extras("p1", "none — no lesson applies", "lessons-v1", db)
    assert get_pick_extras(db)["p1"]["pattern_check"] == "none — no lesson applies"


def test_sizing_ladder_is_in_the_prompt_and_est_win_prob_is_read(tmp_path):
    prompt = build()
    assert "EV 1% to 4% (about 53% to 54.5%): a lean. PICK at 0.25u" in prompt
    assert "EST_WIN_PROB:" in prompt
    assert "there is no edge." not in prompt          # the old pass rule is gone
    from src.self_improving.records import parse_pick_lines
    text = "---\nGAME: x\nBET_TYPE: total\nSELECTION: Under 41.5\nEST_WIN_PROB: 54.5% (EV +4.0%)\nSOURCES: a\n---\n"
    assert parse_pick_lines(text, "EST_WIN_PROB") == {("total", "Under 41.5"): "54.5% (EV +4.0%)"}
    db = tmp_path / "si.db"
    save_pick_extras("p1", "none", "v", db, est_win_prob="54.5% (EV +4.0%)")
    assert get_pick_extras(db)["p1"]["est_win_prob"] == "54.5% (EV +4.0%)"


def test_si_prompt_points_totals_at_the_full_scoring_section_and_asks_for_own_numbers():
    from src.self_improving.prompts import SI_DEEP_DIVE
    text = " ".join(SI_DEEP_DIVE.split())
    assert "take each team's scoring level from section 3b" in text
    assert "OWN_SPREAD: [your own spread before blending toward the market" in text
    assert "OWN_TOTAL: [your own total before blending toward the market" in text


def test_own_numbers_are_read_and_stored(tmp_path):
    from src.self_improving.records import get_game_extras, parse_own_numbers, save_game_extras
    text = ("FAIR_LINE\nOWN_SPREAD: Auburn Tigers +6\nOWN_TOTAL: 44.5\nFAIR_SPREAD: Georgia Bulldogs −7\n"
            "FAIR_TOTAL: 46\nFAIR_WIN_PROB: Georgia Bulldogs 70%\nEND_FAIR_LINE\n")
    assert parse_own_numbers(text, "Georgia Bulldogs", "Auburn Tigers") == (-6.0, 44.5)
    assert parse_own_numbers(text.replace("Auburn Tigers +6", "Georgia Bulldogs −8.5"),
                             "Georgia Bulldogs", "Auburn Tigers") == (-8.5, 44.5)
    assert parse_own_numbers("FAIR_LINE\nFAIR_TOTAL: 46\nEND_FAIR_LINE", "Georgia Bulldogs", "Auburn Tigers") == (None, None)
    bold = "**FAIR_LINE**\n- **OWN_SPREAD:** Georgia Bulldogs −2.5\n- **OWN_TOTAL:** 33.0\n- **FAIR_TOTAL:** 35.5\n"
    assert parse_own_numbers(bold, "Georgia Bulldogs", "Auburn Tigers") == (-2.5, 33.0)
    db = tmp_path / "si.db"
    save_game_extras("g1", 2026, 9, "standard", None, "pack.txt", "lessons-x", 3, "now", db,
                     own_home_spread=-6.0, own_total=44.5)
    row = get_game_extras(2026, 9, db)[0]
    assert row["own_home_spread"] == -6.0 and row["own_total"] == 44.5


def test_every_pass_states_its_lean_and_such_a_pass_is_still_logged_as_a_pass():
    """From si-deep-dive-05938496 (the operator's OK, Nov 3, 2026): passes carry LEAN, LEAN_PRICE, LEAN_WIN_PROB, HELD_BACK_BY."""
    from src.pick_parser import parse_analysis
    from src.self_improving.records import parse_pattern_checks, parse_pick_lines
    prompt = build(allow_defer=True, latest_rerun="Sat Oct 10, 2:00 PM ET")
    for line in ("LEAN: [the side your fair line favors", "LEAN_PRICE:", "LEAN_WIN_PROB:", "HELD_BACK_BY:",
                 "**Every pass states its lean.**"):
        assert line in prompt
    text = ("---\nGAME: Georgia Bulldogs at Alabama Crimson Tide\nBET_TYPE: total\nPASS: Under 47.5 is about +0.6% EV.\n"
            "LEAN: Under 47.5\nLEAN_PRICE: Novig -104\nLEAN_WIN_PROB: 51.6% (EV +0.6%)\nHELD_BACK_BY: blend toward the market\n---\n"
            "---\nGAME: Georgia Bulldogs at Alabama Crimson Tide\nBET_TYPE: spread\nPASS: My number matches the market.\n"
            "LEAN: none\nLEAN_PRICE: none\nLEAN_WIN_PROB: none\nHELD_BACK_BY: my number matches the market\n---\n")
    result = parse_analysis(text, sport="ncaaf", week=6, season=2026)
    assert not result.picks and not result.errors
    assert [(p["bet_type"], p["reason"]) for p in result.passes] == [
        ("total", "Under 47.5 is about +0.6% EV."), ("spread", "My number matches the market.")]
    assert parse_pick_lines(text, "EST_WIN_PROB") == {} and parse_pattern_checks(text) == {}
