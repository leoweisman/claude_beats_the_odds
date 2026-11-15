#!/usr/bin/env python3
"""
Estimated Pinnacle fair figures for NM picks and passes (src/pinnacle_estimate.py).

The results job does this every week; this script builds the past-results file
the estimates need, fills in weeks by hand, and shows what is stored.

Usage:
  # Once: the 2014-2025 results with closing lines, from CFBD (12 calls, cached)
  python scripts/pinnacle_estimate.py --build-history

  # Estimate a week's NM picks and passes by hand (both done by the results job too)
  python scripts/pinnacle_estimate.py --fill --weeks 6 7 8 9 10 11
  python scripts/pinnacle_estimate.py --arm self_improving --fill --weeks 6 7 8 9 10 11

  # What is stored
  python scripts/pinnacle_estimate.py --show
  python scripts/pinnacle_estimate.py --arm self_improving --show --week 11
"""

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.arms import get_arm
from src.cfbd_client import CFBDClient
from src.config_loader import load_config
from src.oddspapi_client import OddsPapiClient
from src.pass_outcomes import get_outcomes
from src.pick_logger import get_picks
from src.pinnacle_estimate import (HISTORY_PATH, build_history, estimate_passes, estimate_picks, estimates_line,
                                   get_estimates, load_history, models_from)

logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def main() -> int:
    parser = argparse.ArgumentParser(description="Estimated Pinnacle fair figures for NM picks and passes.")
    parser.add_argument("--arm", default="control", help="control (default) or self_improving")
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--build-history", action="store_true", help="Save the 2014-2025 results from CFBD")
    parser.add_argument("--cfbd-cache", type=Path, help="Read CFBD responses from this folder (no calls if cached)")
    parser.add_argument("--fill", action="store_true", help="Estimate the given weeks' NM picks and passes")
    parser.add_argument("--weeks", type=int, nargs="+", default=[])
    parser.add_argument("--show", action="store_true", help="List the stored estimates")
    parser.add_argument("--week", type=int, help="With --show: only this week")
    args = parser.parse_args()
    load_env_file()

    if args.build_history:
        cfbd = CFBDClient(cache_dir=args.cfbd_cache) if args.cfbd_cache else CFBDClient()
        count = build_history(cfbd)
        print(f"Saved {count} games to {HISTORY_PATH} ({cfbd.calls_made} CFBD call(s)).")

    arm = get_arm(args.arm)
    db_path = None if arm.is_control else arm.db_path
    if args.fill:
        if not args.weeks:
            print("ERROR: --fill needs --weeks (e.g. --weeks 10 11).")
            return 1
        config, oddspapi, models = load_config(), OddsPapiClient(), models_from(load_history())
        for week in args.weeks:
            picks = get_picks(sport="ncaaf", season=args.season, week=week, db_path=db_path)
            estimate_picks(picks, db_path, oddspapi=oddspapi, models=models)
            estimate_passes(week, args.season, config, db_path, oddspapi=oddspapi,
                            deep_dives_dir=arm.deep_dives_dir, models=models)
            print(f"Week {week}: done")
        print(f"OddsPapi calls made: {oddspapi.calls_made}")

    if args.show or args.fill:
        stored = get_estimates(db_path)
        picks = {p.pick_id: p for p in get_picks(sport="ncaaf", season=args.season, db_path=db_path)}
        passes = {o["pass_id"]: f"pass: {o['side']} {o['line']:+g}" if o["bet_type"] == "spread"
                  else f"pass: {o['side']} {o['line']:g}" for o in get_outcomes(args.season, db_path=db_path)
                  if o.get("line") is not None}
        print(f"\n{arm.label}: estimated Pinnacle fair figures")
        for est in sorted(stored.values(), key=lambda e: (e.week, e.kind, e.item_id)):
            if args.week is not None and est.week != args.week:
                continue
            what = picks[est.item_id].selection if est.item_id in picks else passes.get(est.item_id, est.item_id)
            print(f"  Week {est.week:<2} {est.kind:4} {est.bet_type:6} {what[:40]:40} {est.label():12} {est.describe()}")
        season_picks = [p for p in picks.values() if args.week is None or p.week == args.week]
        line = estimates_line(season_picks, {k: v for k, v in stored.items() if v.clv_pct is not None
                                             and k in picks and picks[k].clv_pct_pinnacle is None})
        if line:
            print(f"\n  Picks vs. Pinnacle fair with estimates: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
