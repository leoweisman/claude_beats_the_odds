#!/usr/bin/env python3
"""
Sunday Lines — Self-Improving arm

Saves this week's opening line: current odds at Sunday 12:00 PM ET, before
the AP poll (scheduled; 3 credits). The Self-Improving deep dives compare it
with Tuesday's odds (and Thursday's, for deferred bets) to see how far the
market has already moved.

If the scheduled pull was missed, --historical buys the same moment from
the historical endpoint (30 credits). The Tuesday run also does that by
itself when no Sunday snapshot exists.

Usage:
  python scripts/sunday_lines.py                  # what the schedule runs
  python scripts/sunday_lines.py --historical     # buy this week's Sunday-noon odds afterwards
  python scripts/sunday_lines.py --week 7 --historical
"""

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config_loader import load_config
from src.odds_client import OddsClient
from src.self_improving.sunday_lines import buy_missed_sunday_lines, load_sunday_snapshot, pull_sunday_lines
from src.line_path import checkpoint_before_run
from src.weekly_job import current_week

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description="Save this week's Sunday-noon odds (Self-Improving arm).")
    parser.add_argument("--week", type=int, default=None, help="Week number (default: this week)")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--historical", action="store_true",
                        help="Buy the Sunday-noon odds from the historical endpoint (30 credits)")
    args = parser.parse_args()

    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1

    now = datetime.now(timezone.utc)
    week = args.week if args.week is not None else current_week(config, now)
    season = args.season or config.get("season", {}).get("year") or now.year
    client = OddsClient(config)
    if not args.historical:
        # The line path's Sunday-noon checkpoint: every game at our books plus Pinnacle, a separate
        # request saved only for the line path (never shown to the deep dives)
        print(f"\n  {checkpoint_before_run(client, config, week, season, 'sun_noon', now)}")

    existing = load_sunday_snapshot(week, season)
    if existing is not None and not args.historical:
        print(f"\n  Week {week} already has a Sunday snapshot ({existing['path'].name}); nothing to do.")
        return 0

    try:
        if args.historical:
            path = buy_missed_sunday_lines(client, week, season, now if args.week is None else _week_day(config, week))
        else:
            path = pull_sunday_lines(client, week, season, now)
    except Exception as e:
        logger.exception("Sunday lines pull failed")
        print(f"\nERROR: the Sunday odds could not be saved ({e}). "
              f"The Tuesday run will buy them from the historical endpoint instead.")
        return 1

    print(f"\n  Week {week}, {season}: Sunday odds saved to {path}")
    if client.credits_remaining is not None:
        print(f"  API credits remaining: {client.credits_remaining}")
    return 0


def _week_day(config: dict, week: int) -> datetime:
    """A moment inside the given football week (its Saturday), for --week with --historical."""
    from datetime import date, timedelta
    from src.game_filter import EASTERN
    saturday = date.fromisoformat(str(config["season"]["week_0_start"])) + timedelta(weeks=week)
    return datetime(saturday.year, saturday.month, saturday.day, 12, tzinfo=EASTERN)


if __name__ == "__main__":
    sys.exit(main())
