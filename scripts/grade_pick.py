#!/usr/bin/env python3
"""
Grade Pick (manual) — CFB Betting Analysis Agent

Grade a game by typing in its final score. Use this when the results job
flagged a pick it couldn't grade automatically (for example, the game fell
outside The-Odds-API's 3-day scores window).

This runs exactly the same grading and CLV code as the nightly job —
there is never a need to edit the database by hand. Closing lines are
looked up from The-Odds-API's historical odds if they aren't recorded yet.

Usage:
  # Grade every ungraded pick on Iowa's game
  python scripts/grade_pick.py --team "Iowa" --home-score 20 --away-score 27

  # Narrow to a week, or correct a score entered wrongly
  python scripts/grade_pick.py --team "Iowa" --week 5 --home-score 20 --away-score 27 --regrade

Afterwards, to send the updated post-mortem email:
  python scripts/post_mortem.py --week 5 --resend
"""

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import get_arm
from src.config_loader import get_bookmakers, load_config
from src.grading import GradingError, format_clv
from src.odds_client import OddsClient
from src.pick_logger import get_picks
from src.results_job import apply_grade, fetch_closing_lines, find_picks_for_team

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Grade a game's picks from a final score you enter.")
    parser.add_argument("--team", required=True, help="Either team in the game (e.g. 'Iowa')")
    parser.add_argument("--home-score", type=int, required=True, help="Final score of the HOME team")
    parser.add_argument("--away-score", type=int, required=True, help="Final score of the AWAY team")
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf", "ncaab", "ncaaw"])
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--week", type=int, default=None, help="Week number (optional)")
    parser.add_argument("--regrade", action="store_true",
                        help="Also re-grade picks that already have a result (to correct a wrong score)")
    parser.add_argument("--yes", action="store_true", help="Don't ask for confirmation")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"],
                        help="Which arm's picks to grade (default: control)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.home_score < 0 or args.away_score < 0:
        print("\nERROR: Scores can't be negative.")
        return 1

    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1
    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year
    arm = get_arm(args.arm)
    db = None if arm.is_control else arm.db_path
    print(f"\n  Arm: {arm.label}")

    picks = find_picks_for_team(args.team, args.sport, season, args.week, db)
    games = {(p.away_team, p.home_team, p.week) for p in picks}
    if not picks:
        print(f"\n  No picks found on a game involving '{args.team}' ({args.sport}, {season}).")
        return 1
    if len(games) > 1:
        print(f"\n  '{args.team}' matches picks on more than one game. Add --week or use a fuller name:")
        for away, home, week in sorted(games, key=lambda g: g[2]):
            print(f"    - Week {week}: {away} at {home}")
        return 1

    away, home, week = next(iter(games))
    to_grade = [p for p in picks if args.regrade or p.result is None]
    print(f"\n  Game:  {away} (away) at {home} (home) — Week {week}, {season}")
    print(f"  Final: {away} {args.away_score}, {home} {args.home_score}")
    if not to_grade:
        print("\n  Every pick on this game is already graded. Use --regrade to correct a score.")
        return 0
    print(f"\n  Picks to grade ({len(to_grade)}):")
    for pick in to_grade:
        already = f"  [currently: {pick.result}]" if pick.result else ""
        print(f"    - {pick.bet_type}: {pick.selection} ({pick.odds:+d}) {pick.unit_size:g}u{already}")

    if not args.yes:
        if not sys.stdin.isatty():
            print("\n  Not graded: add --yes to confirm when running without a keyboard.")
            return 1
        if input("\n  Is the score right, with home and away the right way round? [y/N]: ").strip().lower() != "y":
            print("  Nothing was changed.")
            return 0

    for pick in to_grade:
        try:
            result = apply_grade(pick, args.home_score, args.away_score, db)
            print(f"    {result.upper():5s} {pick.selection}")
        except GradingError as e:
            print(f"    COULD NOT GRADE {pick.selection}: {e}")

    # Closing lines come from historical odds, which have no time limit
    client = OddsClient(config)
    problems = fetch_closing_lines(
        get_picks(sport=args.sport, season=season, week=week, db_path=db),
        client, get_bookmakers(config), datetime.now(timezone.utc), db,
    )

    print("\n  Result:")
    for pick in find_picks_for_team(args.team, args.sport, season, week, db):
        pnl = f"{pick.pnl_units:+.2f}u" if pick.pnl_units is not None else "n/a"
        print(f"    {(pick.result or 'not graded').upper():10s} {pick.selection}: {pnl} | "
              f"CLV same book {format_clv(pick, pick.clv_same_book)}, "
              f"consensus {format_clv(pick, pick.clv_consensus)}")
        if pick.pick_id in problems:
            print(f"      ! closing lines: {problems[pick.pick_id]}")

    print("\n  To send the updated post-mortem email:")
    print(f"    python scripts/post_mortem.py --week {week} --resend" + ("" if arm.is_control else f" --arm {arm.key}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
