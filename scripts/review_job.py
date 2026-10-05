#!/usr/bin/env python3
"""
After-Action Reviews — CFB Betting Analysis Agent

Reviews every graded pick (win, loss or push) that hasn't been reviewed
yet: was the analysis sound, or was something missed or misjudged? Uses
CollegeFootballData.com for what happened in each game. Scheduled Sunday
10:00 AM ET, with a Monday 10:00 AM run for anything graded late; both do
nothing if no graded pick is waiting. No email: read the weekly file in
data/reviews/ (and the season report).

Reviews are never given to the deep dives that make future picks.

Usage:
  python scripts/review_job.py                         # review whatever is waiting
  python scripts/review_job.py --week 5                # one week only
  python scripts/review_job.py --week 5 --rerun        # review a week's picks again (old reviews kept)
  python scripts/review_job.py --dry-run               # temporary copy of the database; files to a temp folder
  python scripts/review_job.py --arm self_improving    # the Self-Improving arm's picks (same reviewer)
"""

import argparse
import logging
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.arms import get_arm
from src.review_job import run_review_job

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description="After-action reviews of graded picks.")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf"])
    parser.add_argument("--week", type=int, default=None, help="Only this week")
    parser.add_argument("--rerun", action="store_true", help="Review again even if already reviewed")
    parser.add_argument("--dry-run", action="store_true", help="Work on a temporary copy; nothing real is saved")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default: {DEFAULT_MODEL})")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving"],
                        help="Which arm's picks to review (default: control)")
    args = parser.parse_args()
    arm = get_arm(args.arm)

    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1
    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year

    temp_dir = db_path = reviews_dir = save_dir = None
    if not arm.is_control:
        db_path, reviews_dir, save_dir = arm.db_path, arm.reviews_dir, arm.reviews_dir / "sessions"
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-review-dry-run-"))
        db_path, reviews_dir, save_dir = temp_dir / "cfb_agent.db", temp_dir / "reviews", temp_dir / "sessions"
        if arm.db_path.exists():
            shutil.copy(arm.db_path, db_path)
        print(f"\n  DRY RUN — temporary copy of the database; review files go to {reviews_dir}")

    cfbd = CFBDClient()
    try:
        report = run_review_job(
            config, season, sport=args.sport, week=args.week, rerun=args.rerun, model=args.model,
            claude_path=find_claude(config.get("claude", {}).get("path", "")) or "", cfbd=cfbd,
            db_path=db_path, reviews_dir=reviews_dir, deep_dives_dir=arm.deep_dives_dir,
            save_dir=save_dir,
        )
    except Exception as e:
        logger.exception("Review job failed")
        print(f"\nERROR: the review job stopped: {type(e).__name__}: {e}")
        return 1

    print(f"\n  {report.message}")
    if report.nothing_to_do:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return 0
    for r in report.reviews:
        print(f"    {r.result.upper():5s} {r.verdict:20s} {r.confidence:7s} {r.pick_id[:8]}"
              + (f"  FLAG: {r.flags[0]}" if r.flags else ""))
    for problem in report.problems:
        print(f"  ! {problem}")
    print(f"  CFBD calls this run: {report.cfbd_calls}"
          + (f" (remaining this month: {cfbd.calls_remaining})" if cfbd.calls_remaining is not None else ""))
    for path in report.files:
        print(f"  Review file: {path}")
    if not args.dry_run:
        try:
            write_exports(args.sport, season, db_path, None if arm.is_control else arm.exports_dir)
        except Exception as e:
            logger.warning("CSV exports were not updated: %s", e)
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
