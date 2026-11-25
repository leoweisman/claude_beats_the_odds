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

from src.arms import CONTROL, Arm, get_arm
from src.config_loader import load_config
from src.self_improving.records import get_game_extras, get_pick_extras
from src.pick_logger import get_deep_dive_games, get_picks
from src.breakdown import breakdown_lines, fair_line_lines, outlier_lines, review_lines
from src.review_log import get_reviews
from src.game_log import get_analyzed_games
from src.grading import format_clv_pct
from src.line_path import season_lines
from src.pinnacle_estimate import estimates_line, stored_for
from src.results_job import CLV_EXPLANATION, SPORT_NAMES, _clv_summary, pinnacle_summary, scan_split, summarize


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Season-to-date performance report.")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf", "ncaab", "ncaaw"], help="Sport (default: ncaaf)")
    parser.add_argument("--output", default="", help="Also write the report to this file")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"],
                        help="Which arm of the experiment (default: control)")
    return parser.parse_args()


def build_report(sport: str, season: int, arm: Arm = CONTROL) -> str:
    """Build the season report as text."""
    db = None if arm.is_control else arm.db_path
    picks = get_picks(sport=sport, season=season, db_path=db)
    estimates = stored_for(picks, db) if sport == "ncaaf" else {}
    games = get_deep_dive_games(sport, season, picks_dir=None if arm.is_control else arm.picks_dir)
    summary = summarize(picks)
    label = f"{SPORT_NAMES.get(sport, sport.upper())} {arm.label}"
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
        f"- Avg CLV % vs. Pinnacle, fair price (0 = break-even): {pinnacle_summary(summary) or 'n/a'}",
    ] + ([f"- The same with estimates for NM picks: {estimates_line(picks, estimates)}"]
         if estimates_line(picks, estimates) else []) + [
        f"- Avg line move, same book: {_clv_summary(summary, 'same_book')}",
        f"- Avg line move, consensus: {_clv_summary(summary, 'consensus')}",
        "",
    ]
    if arm.is_control:
        lines += ["## Did the scan predict value?", "",
                  "Every in-scope game gets a deep dive; the scan's flag is only a label.", ""]
        lines += [f"- {line}" for line in scan_split(picks, games)] or ["- No picks yet."]
    else:
        lines += si_lines(picks, season, db)

    lines += [
        "", "## Week by week", "",
        "Total units and very-high/max picks are shown for information; there is no limit on either.",
        "",
        "| Week | Picks | Total units | Very-high/max picks | Record | P/L | Consensus CLV % | Pinnacle CLV % (fair) | Consensus line move |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for week in sorted({p.week for p in picks}):
        week_summary = summarize([p for p in picks if p.week == week])
        lines.append(
            f"| {week} | {week_summary['picks']} | {week_summary['units']:g}u | "
            f"{week_summary['big_picks']} | {week_summary['record']} | "
            f"{week_summary['pnl']:+.2f}u | {format_clv_pct(week_summary['clv_pct_consensus'])} | "
            f"{pinnacle_summary(week_summary) or 'n/a'} | {_clv_summary(week_summary, 'consensus')} |"
        )

    if estimates:
        lines += ["", "## Estimated Pinnacle figures (NM picks)", "",
                  "Pinnacle had no price at these picks' lines, so the fair price is estimated "
                  "(src/pinnacle_estimate.py). Shown apart from the measured figures, never mixed into them.", "",
                  "| Week | Pick | Odds | Est. Pinnacle fair | How |", "|---|---|---|---|---|"]
        for p in sorted((p for p in picks if p.pick_id in estimates), key=lambda p: (p.week, p.selection)):
            est = estimates[p.pick_id]
            lines.append(f"| {p.week} | {p.selection} | {p.odds:+d} | {est.label()} | {est.describe()} |")

    if sport == "ncaaf":
        lines += ["", "## Line path (CLV through the week)", ""] + season_lines(picks, season, load_config(), db)

    analyzed = get_analyzed_games(sport, season, db_path=db)
    lines += ["", "## CLV by category", ""] + breakdown_lines(picks, analyzed)
    lines += ["## Fair lines vs. the market", ""] + fair_line_lines(picks, analyzed)
    lines += ["", "## Outliers", ""] + outlier_lines(picks)
    lines += ["", "## After-action reviews", ""] + review_lines(picks, get_reviews(sport, season, db_path=db))
    lines += [
        "",
        " ".join(CLV_EXPLANATION),
        "",
        f"For your own combinations, the full data is in {'data/exports/' if arm.is_control else 'data/self_improving/exports/'} "
        "(one CSV of picks, one of games).",
        "",
    ]
    return "\n".join(lines)


def si_lines(picks: list, season: int, db) -> list[str]:
    """Self-Improving only: lookup-tool use, pattern checks, lessons versions, market reads."""
    games = get_game_extras(season, db_path=db)
    extras = get_pick_extras(db)
    lines = ["## How the Self-Improving deep dives worked", ""]
    if not games:
        return lines + ["- No analyzed games yet.", ""]
    lookups = [g["cfbd_lookups"] or 0 for g in games]
    lines.append(f"- CFBD lookups: {sum(lookups)} across {len(games)} deep dive(s) "
                 f"(average {sum(lookups) / len(games):.1f}; {sum(1 for n in lookups if n == 0)} used none)")
    lines.append(f"- Market read given: {sum(1 for g in games if g['market_movement'] or g['market_implied_score'])} of {len(games)} game(s)")
    checks = [extras[p.pick_id]["pattern_check"] for p in picks if p.pick_id in extras]
    named = [c for c in checks if c and not c.lower().startswith("none")]
    lines.append(f"- Pattern check on picks: {len(named)} named a lesson, {len(checks) - len(named)} said none applied "
                 f"(of {len(checks)} pick(s) with a check)")
    versions = sorted({(g["week"], g["lessons_version"]) for g in games})
    lines.append("- Lessons version by week: " + ", ".join(f"Week {w}: {v}" for w, v in versions))
    return lines + [""]


def main() -> int:
    args = parse_args()
    season = args.season
    if season is None:
        try:
            season = load_config().get("season", {}).get("year")
        except FileNotFoundError:
            season = None
        season = season or datetime.now(timezone.utc).year

    report = build_report(args.sport, season, get_arm(args.arm))
    print(report)
    if args.output:
        Path(args.output).write_text(report)
        print(f"Written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
