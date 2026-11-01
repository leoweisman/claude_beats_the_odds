"""
Tests for reading the deep dive's fair line and checking picks against it.
"""

from src.pick_parser import fair_line_conflicts, parse_fair_line
from tests.test_pick_logger import make_pick

HOME, AWAY = "Georgia Bulldogs", "Auburn Tigers"


def block(spread="Georgia Bulldogs -7.5", total="47.5", prob="Georgia Bulldogs 72%", end=True):
    text = "Analysis text...\n\nFAIR_LINE\n"
    if spread is not None:
        text += f"FAIR_SPREAD: {spread}\n"
    if total is not None:
        text += f"FAIR_TOTAL: {total}\n"
    if prob is not None:
        text += f"FAIR_WIN_PROB: {prob}\n"
    return text + ("END_FAIR_LINE\n" if end else "") + "\n---\nGAME: Auburn Tigers at Georgia Bulldogs\n"


class TestParseFairLine:
    def test_home_team_numbers(self):
        fair = parse_fair_line(block(), HOME, AWAY)
        assert (fair.home_spread, fair.total, fair.home_win_pct) == (-7.5, 47.5, 72.0)
        assert fair.problems == []

    def test_away_team_numbers_are_turned_to_the_home_side(self):
        fair = parse_fair_line(block(spread="Auburn Tigers +7.5", prob="Auburn Tigers 28%"), HOME, AWAY)
        assert (fair.home_spread, fair.home_win_pct) == (-7.5, 72.0)

    def test_short_team_names_and_no_percent_sign(self):
        fair = parse_fair_line(block(spread="Auburn +3", prob="Georgia 60"), HOME, AWAY)
        assert (fair.home_spread, fair.home_win_pct) == (-3.0, 60.0)

    def test_typographic_minus_and_en_dash_are_minus_signs(self):
        # "Georgia Bulldogs −7.5" (U+2212) once read as +7.5
        assert parse_fair_line(block(spread="Georgia Bulldogs −7.5"), HOME, AWAY).home_spread == -7.5
        assert parse_fair_line(block(spread="Georgia Bulldogs – 7.5"), HOME, AWAY).home_spread == -7.5
        fair = parse_fair_line(block(spread="Auburn Tigers −3", prob="Auburn Tigers 60%"), HOME, AWAY)
        assert fair.home_spread == 3.0 and not fair.problems

    def test_markdown_list_and_bold_are_read(self):
        # As a Self-Improving run wrote it in the Oct 29, 2026 variance test (no end marker either)
        text = ("**FAIR_LINE**\n- **FAIR_SPREAD:** Georgia Bulldogs −7.5\n* **FAIR_TOTAL**: 47.5\n"
                "- FAIR_WIN_PROB: Georgia Bulldogs 72%\n\n**How the total was built:**\n")
        fair = parse_fair_line(text, HOME, AWAY)
        assert (fair.home_spread, fair.total, fair.home_win_pct) == (-7.5, 47.5, 72.0)
        assert fair.problems == []

    def test_pickem(self):
        assert parse_fair_line(block(spread="PK", prob="Georgia Bulldogs 50%"), HOME, AWAY).home_spread == 0.0

    def test_no_block_at_all(self):
        assert parse_fair_line("Just analysis, no fair line.", HOME, AWAY) is None

    def test_missing_end_marker_still_reads(self):
        assert parse_fair_line(block(end=False), HOME, AWAY).home_spread == -7.5

    def test_missing_and_unreadable_fields_are_listed(self):
        fair = parse_fair_line(block(spread="Alabama -3", total=None, prob="Georgia Bulldogs lots"), HOME, AWAY)
        assert fair.home_spread is None and fair.total is None and fair.home_win_pct is None
        assert len(fair.problems) == 3
        assert any("doesn't name one of the two teams" in p for p in fair.problems)
        assert "no FAIR_TOTAL" in fair.problems

    def test_spread_and_win_chance_pointing_different_ways_is_a_problem(self):
        fair = parse_fair_line(block(prob="Georgia Bulldogs 40%"), HOME, AWAY)
        assert fair.home_spread == -7.5 and fair.home_win_pct == 40.0
        assert any("different favourites" in p for p in fair.problems)


class TestConflicts:
    def spread(self, side, line):
        team = HOME if side == "home" else AWAY
        return make_pick(selection=f"{team} {line:+g}", selection_side=side, line=line)

    def test_pick_agreeing_with_the_fair_line_is_fine(self):
        fair = parse_fair_line(block(spread="Georgia Bulldogs -7.5"), HOME, AWAY)
        assert fair_line_conflicts(fair, [self.spread("away", 10.5)]) == []    # fair +7.5, took +10.5
        assert fair_line_conflicts(fair, [self.spread("home", -6.5)]) == []    # fair -7.5, took -6.5

    def test_pick_on_the_wrong_side_of_its_own_fair_line_is_noted(self):
        fair = parse_fair_line(block(spread="Georgia Bulldogs -1"), HOME, AWAY)
        conflicts = fair_line_conflicts(fair, [self.spread("home", -3)])     # fair -1, took -3
        assert len(conflicts) == 1 and "fair line for this side is -1" in conflicts[0]

    def test_totals(self):
        fair = parse_fair_line(block(total="44.5"), HOME, AWAY)
        under = make_pick(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5)
        over = make_pick(bet_type="total", selection="Over 47.5", selection_side="over", line=47.5)
        assert fair_line_conflicts(fair, [under]) == []
        assert len(fair_line_conflicts(fair, [over])) == 1

    def test_moneylines_are_not_checked(self):
        fair = parse_fair_line(block(), HOME, AWAY)
        ml = make_pick(bet_type="moneyline", selection="Auburn Tigers ML", selection_side="away", line=None, odds=250)
        assert fair_line_conflicts(fair, [ml]) == []
