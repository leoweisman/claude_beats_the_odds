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

  # Also correct the game's analyzed-game records (final score, and the closing figures worked out again from
  # the recorded close by team name), e.g. a pass-only game the feed listed the other way round (Dec 15, 2026)
  python scripts/grade_pick.py --arm self_improving --team "Army" --week 15 --home-score 27 --away-score 24 --game-records --regrade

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
from src.game_context import market_consensus
from src.game_log import get_analyzed_games, update_game_results
from src.line_path import recorded_close
from src.odds_client import CLOSING_SNAPSHOTS_DIR
from src.team_names import match_strength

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
    parser.add_argument("--game-records", action="store_true",
                        help="Also set the game's analyzed-game records: the final score (with --regrade, even if one is "
                             "recorded) and the closing figures again from the recorded close, matched by team name")
    return parser.parse_args()


def correct_game_records(args, season: int, db, config: dict) -> int:
    """
    The analyzed-game records of the game (this arm, every pull timing): final score as entered (home and away as
    in OUR record), and the closing spread, total and moneylines worked out again from the recorded close by team
    name. Post-mortem fields only (update_game_results refuses anything else). Returns how many records changed.
    """
    records = [g for g in get_analyzed_games(args.sport, season, args.week, db)
               if max(match_strength(args.team, g.home_team), match_strength(args.team, g.away_team)) >= 2]
    games = {(g.game_id, g.week) for g in records}
    if len(games) != 1:
        print(f"\n  Game records: {'no' if not games else 'more than one'} game matches '{args.team}'"
              f"{'' if args.week is None else f' in Week {args.week}'}; add --week or a fuller name.")
        return 0
    changed = 0
    for g in records:
        fields = {}
        if g.home_score is None or args.regrade:
            fields.update(home_score=args.home_score, away_score=args.away_score)
        if g.closing_snapshot_time is not None:
            main, _, _, _ = recorded_close(g.game_id, CLOSING_SNAPSHOTS_DIR, snapshot_time=g.closing_snapshot_time)
            if main is not None:
                m = market_consensus(main, get_bookmakers(config), home_team=g.home_team)
                fields.update(closing_home_spread=m["home_spread"], closing_total=m["total"],
                              closing_home_ml=m["home_ml"], closing_away_ml=m["away_ml"])
        if fields:
            update_game_results(g, db, **fields)
            changed += 1
            print(f"    Game record ({g.pull_timing}): {g.away_team} {args.away_score}, {g.home_team} {args.home_score}"
                  + (f"; closing {g.home_team} {fields['closing_home_spread']:+g}, total {fields['closing_total']}"
                     if fields.get("closing_home_spread") is not None else ""))
    return changed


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
        if args.game_records:
            if not args.yes and (not sys.stdin.isatty() or input(
                    "\n  No picks on this game; correct its game records? Home and away as in our record. [y/N]: "
                    ).strip().lower() != "y"):
                print("  Nothing was changed (add --yes to confirm when running without a keyboard).")
                return 1 if not args.yes else 0
            print("\n  No picks on this game; correcting its game records only:")
            return 0 if correct_game_records(args, season, db, config) else 1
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

    if args.game_records:
        print("\n  Game records:")
        correct_game_records(args, season, db, config)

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
