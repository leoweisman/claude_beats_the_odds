"""Tests for the season report's CLV breakdown. No network."""

import pytest

from src.breakdown import (
    MIN_GROUP,
    _weighted_mean_and_range,
    breakdown,
    breakdown_lines,
    fair_line_lines,
    format_total_lean,
    total_lean,
    total_lean_section,
    group_stats,
    outlier_lines,
)
from tests.test_exports import game
from tests.test_pick_logger import make_pick


def test_weighted_mean_and_range():
    mean, low, high = _weighted_mean_and_range([(1.0, 0.10), (0.25, -0.04)])
    assert mean == 0.072
    assert low < mean < high
    assert _weighted_mean_and_range([(1.0, 0.05)]) == (0.05, None, None)
    assert _weighted_mean_and_range([]) == (None, None, None)


def test_group_stats():
    picks = [make_pick(unit_size=1.0, result="win", pnl_units=0.9091, clv_pct_consensus=0.10, clv_pct_same_book=0.08),
             make_pick(unit_size=0.25, result="loss", pnl_units=-0.25, clv_pct_consensus=-0.04)]
    stats = group_stats("road underdog", picks)
    assert (stats.picks, stats.units) == (2, 1.25)
    assert stats.clv_pct_consensus == 0.072 and stats.clv_pct_same_book == 0.08
    assert stats.roi_pct == pytest.approx(52.7, abs=0.1)
    assert stats.too_few is True
    assert group_stats("x", [make_pick(clv_pct_consensus=0.0)] * MIN_GROUP).too_few is False


def test_breakdown_groups_by_category():
    picks = [
        make_pick(clv_pct_consensus=0.05),                                                   # road underdog
        make_pick(selection="Georgia Bulldogs -10.5", selection_side="home", line=-10.5,
                  clv_pct_consensus=-0.02),                                                   # home favourite
        make_pick(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5),
    ]
    sections = dict(breakdown(picks, [game()]))
    assert {g.label for g in sections["Bet type"]} == {"spread", "total"}
    assert {g.label for g in sections["Venue and role"]} == {"road underdog", "home favorite"}
    assert [g.label for g in sections["Over or under (totals)"]] == ["under"]
    assert "Deep-dive prompt version" not in sections            # only one version so far

    two_versions = [game(), game(game_id="evt_other", prompt_version="cfb-deep-dive-new")]
    other = make_pick(game_id="evt_other", clv_pct_consensus=0.01)
    assert "Deep-dive prompt version" in dict(breakdown(picks + [other], two_versions))


def test_report_tables_mark_small_groups():
    text = "\n".join(breakdown_lines([make_pick(clv_pct_consensus=0.05)], [game()]))
    assert "### Venue and role" in text and "road underdog (too few)" in text


def test_fair_line_section():
    assert "No fair lines recorded yet" in fair_line_lines([], [game(fair_home_spread=None, fair_total=None)])[0]
    games = [game(closing_home_spread=-9.5, closing_total=47.5)]      # fair -8.5: spread came toward it
    text = "\n".join(fair_line_lines([make_pick(clv_pct_consensus=0.05)], games))
    assert "Games with a fair line: 1" in text
    assert "spread 2.0 pts, total 1.0 pts" in text
    assert "fair spread by kickoff? toward 1, away 0, no move 0" in text
    assert "fair line 0 to under 3 pts better" in text
    assert "negative leans to unders): -1.0 pts (below 1, above 0, same 0)" in text


def test_outliers():
    picks = [make_pick(selection=f"Pick {i}", clv_pct_consensus=v) for i, v in enumerate([0.13, -0.05, 0.02, 0.0])]
    text = "\n".join(outlier_lines(picks, count=1))
    assert text.index("Pick 0") < text.index("Worst") < text.index("Pick 1")


def test_total_lean_counts_main_runs_only():
    games = [game(fair_total=45.5), game(game_id="b", fair_total=49.5), game(game_id="c", fair_total=47.5),
             game(game_id="d", fair_total=44.5), game(game_id="d", fair_total=40.5, pull_timing="followup"),
             game(game_id="e", fair_total=None)]
    lean = total_lean(games)                                           # market 47.5 throughout
    assert (lean.games, lean.below, lean.above, lean.same) == (4, 2, 1, 1)
    assert lean.average == -0.75 and format_total_lean(lean) == "-0.8 pts (below 2, above 1, same 1)"
    assert format_total_lean(total_lean([])) == "n/a"


def test_total_lean_email_section():
    season = [game(week=5, fair_total=45.5), game(week=6, fair_total=48.5), game(week=7, fair_total=40.5)]
    section = total_lean_section(6, [season[1]], season)               # week 7 is later: left out
    [week_row, season_row] = section.blocks[0].rows
    assert week_row == ["Week 6", "1", "+1.0 pts", "0", "1", "0"]
    assert season_row == ["Season to date", "2", "-0.5 pts", "1", "1", "0"]
    assert total_lean_section(6, [], [game(fair_total=None)]) is None
