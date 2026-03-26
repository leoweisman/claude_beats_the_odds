"""
Unit tests for P&L calculation, CLV, and implied probability.

These tests verify the core math is correct — this is critical
since all performance tracking depends on it.
"""

import pytest

from src.results_scorer import (
    american_to_implied_probability,
    calculate_clv,
    calculate_pnl,
)


# ─── P&L Calculation Tests ───────────────────────────────────────────


class TestCalculatePnl:
    """Tests for calculate_pnl()."""

    # --- Wins at negative odds ---

    def test_win_at_minus_110(self):
        """Standard juice: -110 win on 1 unit = +0.9091 units."""
        result = calculate_pnl(odds=-110, unit_size=1.0, result="win")
        assert round(result, 4) == 0.9091

    def test_win_at_minus_150(self):
        """-150 win on 1 unit = +0.6667 units."""
        result = calculate_pnl(odds=-150, unit_size=1.0, result="win")
        assert round(result, 4) == 0.6667

    def test_win_at_minus_200(self):
        """-200 win on 1 unit = +0.50 units."""
        result = calculate_pnl(odds=-200, unit_size=1.0, result="win")
        assert result == 0.5

    def test_win_at_minus_110_half_unit(self):
        """-110 win on 0.5 units = +0.4545 units."""
        result = calculate_pnl(odds=-110, unit_size=0.5, result="win")
        assert round(result, 4) == 0.4545

    def test_win_at_minus_110_two_units(self):
        """-110 win on 2.0 units = +1.8182 units."""
        result = calculate_pnl(odds=-110, unit_size=2.0, result="win")
        assert round(result, 4) == 1.8182

    # --- Wins at positive odds ---

    def test_win_at_plus_150(self):
        """+150 win on 1 unit = +1.50 units."""
        result = calculate_pnl(odds=150, unit_size=1.0, result="win")
        assert result == 1.5

    def test_win_at_plus_100(self):
        """Even money: +100 win on 1 unit = +1.00 units."""
        result = calculate_pnl(odds=100, unit_size=1.0, result="win")
        assert result == 1.0

    def test_win_at_plus_250(self):
        """+250 win on 1 unit = +2.50 units."""
        result = calculate_pnl(odds=250, unit_size=1.0, result="win")
        assert result == 2.5

    def test_win_at_plus_150_quarter_unit(self):
        """+150 win on 0.25 units = +0.375 units."""
        result = calculate_pnl(odds=150, unit_size=0.25, result="win")
        assert result == 0.375

    def test_win_at_plus_300_one_point_five_units(self):
        """+300 win on 1.5 units = +4.50 units."""
        result = calculate_pnl(odds=300, unit_size=1.5, result="win")
        assert result == 4.5

    # --- Losses ---

    def test_loss_one_unit(self):
        """Loss always = -unit_size, regardless of odds."""
        assert calculate_pnl(odds=-110, unit_size=1.0, result="loss") == -1.0

    def test_loss_half_unit(self):
        assert calculate_pnl(odds=150, unit_size=0.5, result="loss") == -0.5

    def test_loss_two_units(self):
        assert calculate_pnl(odds=-200, unit_size=2.0, result="loss") == -2.0

    def test_loss_quarter_unit(self):
        assert calculate_pnl(odds=100, unit_size=0.25, result="loss") == -0.25

    # --- Pushes ---

    def test_push_returns_zero(self):
        """Push always = 0, regardless of odds or unit size."""
        assert calculate_pnl(odds=-110, unit_size=1.0, result="push") == 0.0
        assert calculate_pnl(odds=250, unit_size=2.0, result="push") == 0.0

    # --- Edge cases and errors ---

    def test_zero_odds_raises(self):
        """American odds of 0 is invalid."""
        with pytest.raises(ValueError, match="cannot be 0"):
            calculate_pnl(odds=0, unit_size=1.0, result="win")

    def test_invalid_result_raises(self):
        with pytest.raises(ValueError, match="Invalid result"):
            calculate_pnl(odds=-110, unit_size=1.0, result="cancelled")

    # --- Real-world scenario checks ---

    def test_standard_scenario_breakeven(self):
        """
        At -110 juice, you need to win ~52.4% to break even.
        Verify: 11 wins and 10 losses at 1u each ≈ +0.0 units.
        """
        total = 0.0
        for _ in range(11):
            total += calculate_pnl(-110, 1.0, "win")
        for _ in range(10):
            total += calculate_pnl(-110, 1.0, "loss")
        # 11 * 0.9091 - 10 * 1.0 = 10.0 - 10.0 = 0.0 (approximately)
        assert round(total, 2) == 0.0

    def test_profitable_week(self):
        """A good week: 4 wins, 2 losses at various odds."""
        total = 0.0
        total += calculate_pnl(-110, 1.0, "win")   # +0.9091
        total += calculate_pnl(150, 0.5, "win")     # +0.75
        total += calculate_pnl(-130, 1.0, "win")    # +0.7692
        total += calculate_pnl(-110, 0.5, "loss")   # -0.50
        total += calculate_pnl(120, 1.0, "win")     # +1.20
        total += calculate_pnl(-110, 1.0, "loss")   # -1.00
        assert round(total, 4) == 2.1283


# ─── Implied Probability Tests ────────────────────────────────────────


class TestImpliedProbability:
    """Tests for american_to_implied_probability()."""

    def test_minus_110(self):
        """Standard -110 ≈ 52.38%."""
        prob = american_to_implied_probability(-110)
        assert round(prob, 4) == 0.5238

    def test_plus_100(self):
        """Even money = 50%."""
        prob = american_to_implied_probability(100)
        assert prob == 0.5

    def test_minus_200(self):
        """-200 = 66.67%."""
        prob = american_to_implied_probability(-200)
        assert round(prob, 4) == 0.6667

    def test_plus_200(self):
        """+200 = 33.33%."""
        prob = american_to_implied_probability(200)
        assert round(prob, 4) == 0.3333

    def test_heavy_favorite(self):
        """-500 = 83.33%."""
        prob = american_to_implied_probability(-500)
        assert round(prob, 4) == 0.8333

    def test_big_underdog(self):
        """+500 = 16.67%."""
        prob = american_to_implied_probability(500)
        assert round(prob, 4) == 0.1667

    def test_zero_odds_raises(self):
        with pytest.raises(ValueError, match="cannot be 0"):
            american_to_implied_probability(0)


# ─── CLV Tests ─────────────────────────────────────────────────────────


class TestCalculateCLV:
    """Tests for calculate_clv()."""

    def test_positive_clv_spread_moved_our_way(self):
        """
        Picked at -110 (52.38%), closed at -130 (56.52%).
        CLV = 56.52% - 52.38% = +4.14% (line moved our way).
        """
        clv = calculate_clv(pick_odds=-110, closing_odds=-130)
        assert round(clv, 4) == 0.0414

    def test_negative_clv_spread_moved_against(self):
        """
        Picked at -130 (56.52%), closed at -110 (52.38%).
        CLV = 52.38% - 56.52% = -4.14% (line moved against us).
        """
        clv = calculate_clv(pick_odds=-130, closing_odds=-110)
        assert round(clv, 4) == -0.0414

    def test_zero_clv_no_movement(self):
        """Same pick and closing odds = 0 CLV."""
        clv = calculate_clv(pick_odds=-110, closing_odds=-110)
        assert clv == 0.0

    def test_positive_clv_underdog(self):
        """
        Picked at +150 (40.00%), closed at +120 (45.45%).
        CLV = 45.45% - 40.00% = +5.45%.
        """
        clv = calculate_clv(pick_odds=150, closing_odds=120)
        assert round(clv, 4) == 0.0545

    def test_clv_zero_odds_raises(self):
        with pytest.raises(ValueError):
            calculate_clv(pick_odds=0, closing_odds=-110)
