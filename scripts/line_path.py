#!/usr/bin/env python3
"""
Line path — CFB Betting Analysis Agent

Odds checkpoints through the week (see src/line_path.py), for both arms'
picks. Nothing here changes a pick; Pinnacle is never shown to a deep dive.

  Scheduled Sunday, Monday, Wednesday, Thursday and Friday 9:00 PM ET (no
  options; Sunday and Monday from Week 13, 2026): takes that evening's
  checkpoint live — every game at our books plus Pinnacle (3 credits) and
  both alternate markets for every game that matters (1 credit per market):
  on Sunday and Monday the games the scope rules predict, later in the week
  every game either arm analyzed, plus any bet's alternates. If the Mac ran
  it late (more than 90 minutes after 9 PM) it does nothing, and the results
  job buys that checkpoint afterwards instead.

Usage:
  python scripts/line_path.py                              # the scheduled checkpoint, if due
  python scripts/line_path.py --show --week 7              # each pick's CLV through the week, both arms
  python scripts/line_path.py --fill --week 6 --estimate   # what filling the gaps would buy (no credits)
  python scripts/line_path.py --fill --week 6              # buy missing checkpoints, then work out the path
  python scripts/line_path.py --take wed_9pm --week 7      # take one checkpoint live right now (by hand)
"""

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import ARMS
from src.config_loader import load_config
from src.pass_outcomes import all_stand_ins
from src.line_path import (CHECKPOINT_NAMES, PATH_EXPLANATION, arm_db_paths, fill_week, get_path, live_label_for,
                           path_table, screen_bets, screen_summary, split_lines, take_live_checkpoint, update_arm,
                           analyzed_game_ids, predicted_scope)
from src.odds_client import OddsClient
from src.pick_logger import get_picks

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description="Odds checkpoints through the week (the line path).")
    parser.add_argument("--week", type=int, default=None)
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--show", action="store_true", help="Print each pick's CLV through the week")
    parser.add_argument("--fill", action="store_true", help="Buy missing checkpoints and alternate lines")
    parser.add_argument("--estimate", action="store_true", help="With --fill: only count what would be bought")
    parser.add_argument("--take", choices=list(CHECKPOINT_NAMES), help="Take this checkpoint live now")
    args = parser.parse_args()

    config = load_config()
    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year
    client = OddsClient(config)
    dbs = arm_db_paths()

    if args.fill or args.show or args.take:
        if args.week is None:
            print("\nERROR: --fill, --show and --take need --week.")
            return 1
    if args.take:
        print(f"\n  {take_live_checkpoint(client, config, args.week, season, args.take, dbs, extra=all_stand_ins(args.week, season, config, dbs))}")
    elif args.fill:
        report = fill_week(client, config, args.week, season, dbs, estimate=args.estimate,
                           extra=all_stand_ins(args.week, season, config, dbs))
        for message in report.messages or ["Nothing to buy: the week's line path is complete."]:
            print(f"  {message}")
        what = "would cost about" if args.estimate else "used about"
        print(f"\n  Week {args.week}: {what} {report.estimated_credits} credits"
              + ("" if args.estimate else f" ({report.boards_bought} board(s), "
                                          f"{report.alt_markets_bought} alternate market(s))"))
    elif not args.show:
        due = live_label_for(datetime.now(timezone.utc), config)
        if due is None:
            print("\n  No line-path checkpoint is due now (Sun/Mon/Wed/Thu/Fri 9:00-10:30 PM ET). "
                  "Anything missed is bought by the results job.")
            return 0
        week, label = due
        try:
            now = datetime.now(timezone.utc)
            # Both alternate markets live for every game that matters now: before the Tuesday runs (Sunday and
            # Monday) the games the scope rules predict, afterwards every game either arm analyzed
            games = (lambda board: predicted_scope(board, config, week, now)) if label in ("sun_9pm", "mon_9pm") \
                else analyzed_game_ids(week, season, dbs)
            print(f"\n  {take_live_checkpoint(client, config, week, season, label, dbs, now, extra=all_stand_ins(week, season, config, dbs), games=games)}")
        except Exception as e:
            logger.exception("Line-path checkpoint failed")
            print(f"\n  The {label} checkpoint was not taken ({e}); the results job will buy it afterwards.")
            return 1
        args.week = week

    # Work out (and save) both arms' paths from whatever checkpoints exist
    if not args.estimate:
        for arm in ARMS.values():
            update_arm(args.week, season, config, arm.db_path)
    if args.show:
        for arm in ARMS.values():
            picks = get_picks(sport="ncaaf", season=season, week=args.week, db_path=arm.db_path)
            paths = get_path(arm.db_path, [p.pick_id for p in picks])
            print(f"\n{arm.label} — Week {args.week}, {season}: EV vs Pinnacle fair at each checkpoint\n")
            if not picks:
                print("  No picks.")
                continue
            print("\n".join("  " + line for line in path_table(picks, paths)))
            print("\n" + "\n".join("  " + line for line in split_lines(picks, paths)))
        print("\n" + "\n".join("  " + line for line in PATH_EXPLANATION))
        print("\nAnalysis-free benchmark (same for both arms):")
        print("\n".join("  " + line for line in screen_summary(screen_bets(args.week, season, config))))
    if client.credits_remaining is not None:
        print(f"\n  API credits remaining: {client.credits_remaining}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
