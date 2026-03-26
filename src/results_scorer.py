"""
Results scorer for the CFB Betting Analysis Agent.

Handles P&L calculation, closing line value (CLV), and summary
generation for weekly and season-long performance.

P&L Rules (American odds):
  - Win at negative odds (e.g., -110): profit = unit_size * (100 / abs(odds))
  - Win at positive odds (e.g., +150): profit = unit_size * (odds / 100)
  - Loss: pnl = -1 * unit_size
  - Push: pnl = 0
"""

import logging
from typing import Optional

from src.data_models import Pick, WeeklyReport
from src.pick_logger import get_picks, update_pick_result

logger = logging.getLogger(__name__)


def calculate_pnl(odds: int, unit_size: float, result: str) -> float:
    """
    Calculate profit/loss for a single pick.

    Args:
        odds: American odds (e.g., -110, +150).
        unit_size: Bet size in units (e.g., 1.0).
        result: 'win', 'loss', or 'push'.

    Returns:
        Profit/loss in units. Positive = profit, negative = loss.

    Raises:
        ValueError: If odds is 0 or result is invalid.
    """
    if odds == 0:
        raise ValueError("American odds cannot be 0.")

    if result == "push":
        return 0.0

    if result == "loss":
        return -1.0 * unit_size

    if result == "win":
        if odds < 0:
            # Negative odds: profit = unit_size * (100 / abs(odds))
            # e.g., -110 → profit = 1.0 * (100/110) = 0.9091
            return unit_size * (100.0 / abs(odds))
        else:
            # Positive odds: profit = unit_size * (odds / 100)
            # e.g., +150 → profit = 1.0 * (150/100) = 1.50
            return unit_size * (odds / 100.0)

    raise ValueError(f"Invalid result: '{result}'. Must be 'win', 'loss', or 'push'.")


def calculate_clv(pick_odds: int, closing_odds: int) -> float:
    """
    Calculate Closing Line Value (CLV).

    CLV = implied probability of closing line - implied probability of pick line.
    Positive CLV means the pick got a better number than the closing line.

    Args:
        pick_odds: American odds at time of pick.
        closing_odds: Closing line American odds.

    Returns:
        CLV as a decimal (e.g., 0.03 = 3% CLV).

    Raises:
        ValueError: If odds is 0.
    """
    pick_prob = american_to_implied_probability(pick_odds)
    closing_prob = american_to_implied_probability(closing_odds)

    # If we bet on a side, positive CLV means the closing line implies
    # a higher probability than what we got (line moved our way).
    return closing_prob - pick_prob


def american_to_implied_probability(odds: int) -> float:
    """
    Convert American odds to implied probability (no-vig).

    Args:
        odds: American odds (e.g., -110, +150).

    Returns:
        Implied probability as a decimal (0 to 1).

    Raises:
        ValueError: If odds is 0.
    """
    if odds == 0:
        raise ValueError("American odds cannot be 0.")

    if odds < 0:
        # Negative odds: prob = abs(odds) / (abs(odds) + 100)
        # e.g., -110 → 110/210 = 0.5238
        return abs(odds) / (abs(odds) + 100.0)
    else:
        # Positive odds: prob = 100 / (odds + 100)
        # e.g., +150 → 100/250 = 0.40
        return 100.0 / (odds + 100.0)


def score_pick(pick: Pick, result: str, closing_odds: Optional[int] = None) -> Pick:
    """
    Score a single pick and return the updated Pick object.

    Also updates the pick in the database.

    Args:
        pick: The Pick to score.
        result: 'win', 'loss', or 'push'.
        closing_odds: Optional closing line odds for CLV.

    Returns:
        Updated Pick with result and pnl_units filled in.
    """
    pnl = calculate_pnl(pick.odds, pick.unit_size, result)

    pick.result = result
    pick.pnl_units = round(pnl, 4)
    if closing_odds is not None:
        pick.closing_odds = closing_odds

    update_pick_result(
        pick_id=pick.pick_id,
        result=result,
        pnl_units=pick.pnl_units,
        closing_odds=closing_odds,
    )

    return pick


def generate_weekly_summary(
    season: int,
    week: int,
    sport: Optional[str] = None,
) -> WeeklyReport:
    """
    Generate a summary report for a specific week.

    Args:
        season: Season year.
        week: Week number.
        sport: Optional sport filter.

    Returns:
        WeeklyReport with aggregated stats.
    """
    picks = get_picks(sport=sport, season=season, week=week)

    wins = sum(1 for p in picks if p.result == "win")
    losses = sum(1 for p in picks if p.result == "loss")
    pushes = sum(1 for p in picks if p.result == "push")
    record = f"{wins}-{losses}-{pushes}"

    weekly_pnl = sum(p.pnl_units for p in picks if p.pnl_units is not None)

    # Calculate average CLV for scored picks that have closing odds
    clv_values = []
    for p in picks:
        if p.closing_odds is not None and p.odds != 0:
            clv_values.append(calculate_clv(p.odds, p.closing_odds))
    avg_clv = sum(clv_values) / len(clv_values) if clv_values else None

    # Get season cumulative P&L
    season_picks = get_picks(sport=sport, season=season)
    season_pnl = sum(p.pnl_units for p in season_picks if p.pnl_units is not None)

    return WeeklyReport(
        week=week,
        season=season,
        sport=sport or "ncaaf",
        total_picks=len(picks),
        record=record,
        weekly_pnl=round(weekly_pnl, 4),
        season_pnl=round(season_pnl, 4),
        avg_clv=round(avg_clv, 4) if avg_clv is not None else None,
        picks=picks,
    )


def generate_season_summary(
    season: int,
    sport: Optional[str] = None,
) -> dict:
    """
    Generate a season-to-date summary.

    Args:
        season: Season year.
        sport: Optional sport filter.

    Returns:
        Dictionary with season stats.
    """
    picks = get_picks(sport=sport, season=season)
    scored = [p for p in picks if p.result is not None]

    wins = sum(1 for p in scored if p.result == "win")
    losses = sum(1 for p in scored if p.result == "loss")
    pushes = sum(1 for p in scored if p.result == "push")

    total_pnl = sum(p.pnl_units for p in scored if p.pnl_units is not None)

    # CLV stats
    clv_values = []
    for p in scored:
        if p.closing_odds is not None:
            clv_values.append(calculate_clv(p.odds, p.closing_odds))
    avg_clv = sum(clv_values) / len(clv_values) if clv_values else None

    # Weeks played
    weeks_played = sorted(set(p.week for p in scored))

    # ROI calculation
    total_risked = sum(p.unit_size for p in scored)
    roi = (total_pnl / total_risked * 100) if total_risked > 0 else 0.0

    return {
        "season": season,
        "sport": sport or "all",
        "total_picks": len(scored),
        "unscored_picks": len(picks) - len(scored),
        "record": f"{wins}-{losses}-{pushes}",
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "win_rate": wins / len(scored) * 100 if scored else 0.0,
        "total_pnl": round(total_pnl, 4),
        "total_risked": round(total_risked, 4),
        "roi_pct": round(roi, 2),
        "avg_clv": round(avg_clv, 4) if avg_clv is not None else None,
        "weeks_played": weeks_played,
    }


def format_season_report(summary: dict) -> str:
    """Format a season summary dict into a readable string."""
    lines = []
    lines.append(f"\n{'='*50}")
    lines.append(f"  SEASON REPORT — {summary['season']} ({summary['sport'].upper()})")
    lines.append(f"{'='*50}")
    lines.append(f"  Record:       {summary['record']}")
    lines.append(f"  Win Rate:     {summary['win_rate']:.1f}%")
    lines.append(f"  Total P&L:    {summary['total_pnl']:+.2f} units")
    lines.append(f"  Total Risked: {summary['total_risked']:.2f} units")
    lines.append(f"  ROI:          {summary['roi_pct']:+.1f}%")

    if summary["avg_clv"] is not None:
        lines.append(f"  Avg CLV:      {summary['avg_clv']:+.4f}")

    if summary["unscored_picks"] > 0:
        lines.append(f"  Unscored:     {summary['unscored_picks']} picks pending")

    lines.append(f"  Weeks:        {summary['weeks_played']}")
    lines.append(f"{'='*50}\n")
    return "\n".join(lines)
