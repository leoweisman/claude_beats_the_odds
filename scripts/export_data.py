#!/usr/bin/env python3
"""
Export Data — CFB Betting Analysis Agent

Rewrite the season's CSV files from the database (no API calls):

  data/exports/{sport}_{season}_picks.csv   one row per pick, with every category label
  data/exports/{sport}_{season}_games.csv   one row per analyzed game, passes included

The weekly job and the results job already do this after every run; use
this to refresh them by hand.

Usage:
  python scripts/export_data.py --season 2026
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import get_arm
from src.config_loader import load_config
from src.exports import write_exports


def main() -> int:
    parser = argparse.ArgumentParser(description="Rewrite the season's CSV exports from the database.")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf", "ncaab", "ncaaw"], help="Sport (default: ncaaf)")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"],
                        help="Which arm of the experiment (default: control)")
    args = parser.parse_args()
    arm = get_arm(args.arm)

    season = args.season
    if season is None:
        try:
            season = load_config().get("season", {}).get("year")
        except FileNotFoundError:
            season = None
        season = season or datetime.now(timezone.utc).year

    picks_path, games_path = (write_exports(args.sport, season) if arm.is_control
                              else write_exports(args.sport, season, arm.db_path, arm.exports_dir))
    print(f"  Picks: {picks_path}")
    print(f"  Games: {games_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
