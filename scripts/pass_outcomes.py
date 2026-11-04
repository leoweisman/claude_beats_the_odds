#!/usr/bin/env python3
"""
Pass Outcomes — CFB Betting Analysis Agent

What each pass's lean would have been worth (src/pass_outcomes.py), for both
arms: a stand-in 1-unit bet on the side the deep dive's fair line leaned, at
the best New York price at the decision, measured at every line-path
checkpoint and at the close. The results job does this every week; this
script fills in past weeks and shows the numbers.

Usage:
  python scripts/pass_outcomes.py --week 7 --fill --estimate   # what filling Week 7 would cost (nothing bought)
  python scripts/pass_outcomes.py --week 7 --fill              # buy what's missing and work everything out
  python scripts/pass_outcomes.py --show                       # the season's numbers, by arm
"""

import argparse
import logging
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.arms import ARMS
from src.config_loader import load_config
from src.line_path import arm_db_paths, fill_week
from src.odds_client import OddsClient
from src.pass_outcomes import all_stand_ins, close_passes, get_outcomes, update_pass_path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def _pct(values: list[float]) -> str:
    return f"{statistics.mean(values) * 100:+.1f}% ({len(values)}, {sum(v > 0 for v in values)} positive)" if values else "—"


def show(season: int) -> None:
    for arm in ARMS.values():
        rows = get_outcomes(season, db_path=arm.db_path)
        if not rows:
            print(f"\n  {arm.label}: no pass outcomes recorded.")
            continue
        print(f"\n  {arm.label} — {len(rows)} pass(es) in Weeks {min(r['week'] for r in rows)}–{max(r['week'] for r in rows)}")
        for bet_type in ("spread", "total", "moneyline", None):
            rs = [r for r in rows if bet_type in (None, r["bet_type"]) and r["lean"] == "lean"]
            name = bet_type or "all"
            graded = [r for r in rs if r["pnl_units"] is not None]
            print(f"    {name:<10} leaned {len(rs):>3} | at decision vs Pinnacle fair "
                  f"{_pct([r['ev_at_decision'] for r in rs if r['ev_at_decision'] is not None])} | at the close "
                  f"{_pct([r['clv_pct_pinnacle'] for r in rs if r['clv_pct_pinnacle'] is not None])} | vs median "
                  f"{_pct([r['clv_pct_consensus'] for r in rs if r['clv_pct_consensus'] is not None])} | lean side "
                  f"{sum(r['result'] == 'win' for r in graded)}-{sum(r['result'] == 'loss' for r in graded)} "
                  f"{sum(r['pnl_units'] for r in graded):+.2f}u")


def main() -> int:
    parser = argparse.ArgumentParser(description="What each pass's lean would have been worth, for both arms.")
    parser.add_argument("--week", type=int, default=None)
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--fill", action="store_true", help="Buy missing data for --week and work out its passes")
    parser.add_argument("--estimate", action="store_true", help="With --fill: only count what would be bought")
    parser.add_argument("--show", action="store_true", help="Print the season's numbers by arm")
    args = parser.parse_args()

    load_env_file()
    config = load_config()
    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year
    if args.show:
        show(season)
        return 0
    if not args.fill or args.week is None:
        parser.error("use --show, or --fill with --week")

    client = OddsClient(config)
    dbs = arm_db_paths()
    extra = all_stand_ins(args.week, season, config, dbs)
    fill = fill_week(client, config, args.week, season, dbs, estimate=args.estimate, extra=extra)
    for message in fill.messages:
        print(f"  Line path: {message}")
    credits = fill.estimated_credits
    for arm in ARMS.values():
        if not args.estimate:
            update_pass_path(args.week, season, config, arm.db_path)
        report = close_passes(client, config, args.week, season, arm.db_path, deep_dives_dir=arm.deep_dives_dir,
                              estimate=args.estimate)
        credits += report.estimated_credits
        for message in report.messages:
            print(f"  {arm.label}, close: {message}")
        if report.stored:
            print(f"  {arm.label}: {report.stored} pass(es) measured")
    print(f"\n  Week {args.week}: {'would cost about' if args.estimate else 'used about'} {credits} credits"
          + (f"; credits remaining {client.get_remaining_credits()}" if client.get_remaining_credits() is not None else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
