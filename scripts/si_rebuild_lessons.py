#!/usr/bin/env python3
"""
Rebuild Lessons — Self-Improving arm

Builds the lessons list and case cards for this week's Self-Improving deep
dives (scheduled Monday 12:00 PM ET, after the Sunday and Monday reviews):
a card for each newly reviewed Self-Improving pick, and a lessons list
rewritten from every card. Uses the Week 5 seed plus the Self-Improving
arm's own reviews only — never the Control's reviews from Week 6 on. No email.

If nothing new was reviewed, last week's lessons carry over without
starting Claude. Read the result in data/self_improving/lessons/.

Usage:
  python scripts/si_rebuild_lessons.py                 # this week
  python scripts/si_rebuild_lessons.py --week 7

  # After a week's reviews were re-run under a new review prompt (operator's OK only):
  # retire that week's cards (archived in cards_retired.json); the next rebuild writes them again
  python scripts/si_rebuild_lessons.py --retire-cards-week 6 --reason "why"

  # Rebuild a week's lessons list again although nothing new was reviewed, e.g. after the
  # builder's rules changed (operator's OK only); the old file goes to lessons/superseded/
  python scripts/si_rebuild_lessons.py --week 9 --rebuild --reason "why"
"""

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.self_improving.lessons import rebuild_lessons, retire_card_ids, retire_cards
from src.weekly_job import current_week

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild the Self-Improving lessons and case cards.")
    parser.add_argument("--week", type=int, default=None, help="The week whose deep dives will use them (default: this week)")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--retire-cards-week", type=int, default=None,
                        help="Only retire this week's cards (no rebuild); the next rebuild writes them again")
    parser.add_argument("--retire-card", nargs="+", default=None, metavar="CARD_ID",
                        help="Only retire these cards (pick or pass ids; no rebuild); needs --reason")
    parser.add_argument("--rebuild", action="store_true",
                        help="Rebuild the week's lessons again even with no new reviews (needs --reason)")
    parser.add_argument("--reason", default="", help="Required with --retire-cards-week and --rebuild")
    args = parser.parse_args()

    if args.retire_card:
        try:
            ids = retire_card_ids(args.retire_card, args.reason)
        except ValueError as e:
            print(f"\nERROR: {e}")
            return 1
        print(f"\n  Retired {len(ids)} card(s) (kept in cards_retired.json): {', '.join(ids)}")
        return 0

    if args.retire_cards_week is not None:
        try:
            ids = retire_cards(args.retire_cards_week, args.reason)
        except ValueError as e:
            print(f"\nERROR: {e}")
            return 1
        print(f"\n  Retired {len(ids)} Week {args.retire_cards_week} card(s) (kept in cards_retired.json); "
              "the next rebuild writes them again from the newest reviews.")
        return 0

    if args.rebuild and not args.reason.strip():
        print("\nERROR: --rebuild needs a --reason.")
        return 1

    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1
    now = datetime.now(timezone.utc)
    week = args.week if args.week is not None else current_week(config, now)
    season = args.season or config.get("season", {}).get("year") or now.year

    report = rebuild_lessons(
        week, season, model=args.model,
        effort=config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT),
        claude_path=find_claude(config.get("claude", {}).get("path", "")) or "",
        rebuild_reason=args.reason if args.rebuild else "",
    )
    print(f"\n  {report.message}")
    for problem in report.problems:
        print(f"  ! {problem}")
    if report.path:
        print(f"  Saved: {report.path}")
    return 0 if report.path else 1


if __name__ == "__main__":
    sys.exit(main())
