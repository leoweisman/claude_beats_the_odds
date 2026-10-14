#!/usr/bin/env python3
"""
Current CLV of upcoming picks — CFB Betting Analysis Agent

Pulls the current odds and shows, for every logged pick that hasn't kicked
off yet, what its CLV % would be if the game started now: at the pick's
book, against the median of our books, and against Pinnacle's fair price.
Each arm is listed separately (a pick both arms made appears in both).

For the operator only: nothing is logged, saved or emailed. Costs 3 credits,
plus 1 per game and market whose alternate lines are needed (a book has
moved off a pick's number); --no-alternates skips those (such picks may show NM).

Usage:
  python scripts/current_clv.py                       # both arms, every upcoming pick
  python scripts/current_clv.py --arm self_improving  # one arm
  python scripts/current_clv.py --week 7
  python scripts/current_clv.py --no-alternates       # 3 credits flat
"""

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import ARMS
from src.config_loader import load_config
from src.current_clv import current_clv, format_table, pull_current_odds, upcoming_picks
from src.odds_client import OddsAPIError, OddsClient

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")


def main() -> int:
    parser = argparse.ArgumentParser(description="Current CLV of upcoming picks (nothing is logged).")
    parser.add_argument("--arm", choices=["both", *ARMS], default="both")
    parser.add_argument("--week", type=int, default=None, help="Only this week (default: every upcoming pick)")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf"])
    parser.add_argument("--no-alternates", action="store_true",
                        help="Don't pull alternate lines (saves credits; moved picks may show NM)")
    args = parser.parse_args()

    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1
    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year
    arms = list(ARMS.values()) if args.arm == "both" else [ARMS[args.arm]]

    picks = {arm.key: upcoming_picks(arm.db_path, season, args.sport, args.week) for arm in arms}
    every = [p for ps in picks.values() for p in ps]
    if not every:
        print("\nNo upcoming picks (everything has kicked off or been graded). No odds were pulled.")
        return 0

    client = OddsClient(config)
    try:
        main_games, extra = pull_current_odds(client, every, config, args.sport, alternates=not args.no_alternates)
    except OddsAPIError as e:
        print(f"\nERROR: {e}")
        return 1

    pulled = datetime.now(timezone.utc).astimezone().strftime("%a %b %-d, %-I:%M %p %Z")
    print(f"\nCurrent CLV as of {pulled} — if each game kicked off now (nothing logged)")
    print("CLV book / median: pick price vs. the current price at the pick's line. "
          "Pinnacle: EV vs. its fair (no-vig) price; 0 = break-even.")
    for arm in arms:
        print(format_table(arm.label, current_clv(picks[arm.key], main_games, extra, config)))
    alt_calls = sum(len(v) for v in extra.values())
    print(f"Odds requests: main board + {alt_calls} alternate-line pull(s). "
          f"Credits remaining: {client.credits_remaining if client.credits_remaining is not None else 'unknown'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
