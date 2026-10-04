#!/usr/bin/env python3
"""
Season Report — CFB Betting Analysis Agent

Season-to-date performance: record, profit/loss, ROI, closing line value,
a week-by-week table, the scan-flagged vs. not-flagged comparison (does
the weekly scan's flag actually point to value?), CLV broken down by
category, how the deep dives' fair lines compare with the market, and the
biggest outliers against the close.

Reads the picks database only — no API calls.

Usage:
  python scripts/season_report.py --season 2026
  python scripts/season_report.py --season 2026 --output report.md
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config_loader import load_config
from src.pick_logger import get_deep_dive_games, get_picks
from src.breakdown import breakdown_lines, fair_line_lines, outlier_lines, review_lines
from src.review_log import get_reviews
from src.game_log import get_analyzed_games
from src.grading import format_clv_pct
from src.results_job import CLV_EXPLANATION, SPORT_NAMES, _clv_summary, scan_split, summarize


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Season-to-date performance report.")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf", "ncaab", "ncaaw"], help="Sport (default: ncaaf)")
    parser.add_argument("--output", default="", help="Also write the report to this file")
    return parser.parse_args()


def build_report(sport: str, season: int) -> str:
    """Build the season report as text."""
    picks = get_picks(sport=sport, season=season)
    games = get_deep_dive_games(sport, season)
    summary = summarize(picks)
    label = SPORT_NAMES.get(sport, sport.upper())
    roi = f"{summary['roi_pct']:+.1f}%" if summary["roi_pct"] is not None else "n/a"

    lines = [
        f"# {label} Season Report — {season}",
        "",
        f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "## Season to date",
        "",
        f"- Picks: {summary['picks']} ({summary['graded']} graded, {summary['ungraded']} not graded yet)",
        f"- Total units: {summary['units']:g}u; very-high/max confidence picks: {summary['big_picks']}",
        f"- Record: {summary['record']} (W-L-P)",
        f"- Profit/loss: {summary['pnl']:+.2f}u on {summary['risked']:g}u risked (ROI {roi})",
        f"- Avg CLV %, same book: {format_clv_pct(summary['clv_pct_same_book'])}",
        f"- Avg CLV %, consensus: {format_clv_pct(summary['clv_pct_consensus'])}",
        f"- Avg line move, same book: {_clv_summary(summary, 'same_book')}",
        f"- Avg line move, consensus: {_clv_summary(summary, 'consensus')}",
        "",
        "## Did the scan predict value?",
        "",
        "Every in-scope game gets a deep dive; the scan's flag is only a label.",
        "",
    ]
    lines += [f"- {line}" for line in scan_split(picks, games)] or ["- No picks yet."]

    lines += [
        "", "## Week by week", "",
        "Total units and very-high/max picks are shown for information; there is no limit on either.",
        "",
        "| Week | Picks | Total units | Very-high/max picks | Record | P/L | Consensus CLV % | Consensus line move |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for week in sorted({p.week for p in picks}):
        week_summary = summarize([p for p in picks if p.week == week])
        lines.append(
            f"| {week} | {week_summary['picks']} | {week_summary['units']:g}u | "
            f"{week_summary['big_picks']} | {week_summary['record']} | "
            f"{week_summary['pnl']:+.2f}u | {format_clv_pct(week_summary['clv_pct_consensus'])} | "
            f"{_clv_summary(week_summary, 'consensus')} |"
        )

    analyzed = get_analyzed_games(sport, season)
    lines += ["", "## CLV by category", ""] + breakdown_lines(picks, analyzed)
    lines += ["## Fair lines vs. the market", ""] + fair_line_lines(picks, analyzed)
    lines += ["", "## Outliers", ""] + outlier_lines(picks)
    lines += ["", "## After-action reviews", ""] + review_lines(picks, get_reviews(sport, season))
    lines += [
        "",
        " ".join(CLV_EXPLANATION),
        "",
        "For your own combinations, the full data is in data/exports/ (one CSV of picks, one of games).",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    args = parse_args()
    season = args.season
    if season is None:
        try:
            season = load_config().get("season", {}).get("year")
        except FileNotFoundError:
            season = None
        season = season or datetime.now(timezone.utc).year

    report = build_report(args.sport, season)
    print(report)
    if args.output:
        Path(args.output).write_text(report)
        print(f"Written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
