#!/usr/bin/env python3
"""
Self-Improving Weekly Job — CFB Betting Analysis Agent

The Self-Improving arm's unattended Tuesday run (scheduled 11:00 PM Eastern,
alongside the Control): same in-scope games as the Control, no scan, and a
deep dive on every game with the line movement since Sunday noon, the CFBD
data pack, the CFBD lookup tool, and the lessons and case cards. Logs to the
Self-Improving database and sends its own picks email
("[CFB Self-Improving] Agent Picks — ...").

Usage:
  python scripts/si_weekly_job.py                                  # the real run
  python scripts/si_weekly_job.py --dry-run --max-deep-dives 2     # rehearsal, email printed
  python scripts/si_weekly_job.py --dry-run --max-deep-dives 2 --as-of 2026-10-06T23:00-04:00
  python scripts/si_weekly_job.py --retry                          # after a failure: only games with no completed deep dive

  # Full rehearsal that emails the (unlogged) test picks, subject marked as a rehearsal
  python scripts/si_weekly_job.py --dry-run --send-test-email --as-of 2026-10-06T23:00-04:00
"""

import argparse
import logging
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.arms import SELF_IMPROVING, get_arm
from src.cfbd_client import CFBDClient
from src.arms import SI_CFBD_CACHE_DIR
from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.game_log import get_analyzed_games
from src.notifier import send_email, send_picks_email
from src.odds_client import OddsClient
from src.game_log import log_run_note
from src.pick_logger import get_picks
from src.self_improving.weekly import SIPaths, default_paths, run_si_weekly_job
from src.weekly_job import SPORT, WeeklyJobError, current_week
from src.line_path import checkpoint_before_run
from src.option_b import pinnacle_for_run

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

LABEL = SELF_IMPROVING.label


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Self-Improving arm's weekly analysis.")
    parser.add_argument("--week", type=int, default=None, help="Week number (default: worked out from config)")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Work in a temporary folder (copy of the Self-Improving database) and print the email")
    parser.add_argument("--max-deep-dives", type=int, default=None, help="Safety cap on deep dives")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default: {DEFAULT_MODEL})")
    parser.add_argument("--as-of", default="", help="Dry runs only: act as if it were this time (ISO format)")
    parser.add_argument("--retry", action="store_true",
                        help="Only analyze games that have no completed deep dive yet this week (after a failure)")
    parser.add_argument("--send-test-email", action="store_true",
                        help="Dry runs only: send the email for real, subject marked 'REHEARSAL (not logged)'")
    parser.add_argument("--arm", default="self_improving", choices=["self_improving", "option_b"],
                        help="self_improving (default), or option_b: the Option B test arm (same analysis, Pinnacle's "
                             "current prices shown; its own folder)")
    parser.add_argument("--note", default="",
                        help="A note about this run (e.g. a delayed start), saved in the run_notes table and shown in the email")
    args = parser.parse_args()
    if args.as_of and not args.dry_run:
        parser.error("--as-of can only be used with --dry-run")
    if args.send_test_email and not args.dry_run:
        parser.error("--send-test-email can only be used with --dry-run")
    return args


def send_error_email(config: dict, error: str) -> None:
    try:
        send_email(
            f"[CFB {LABEL}] Weekly job FAILED — no picks were made",
            f"The {LABEL} weekly analysis stopped and did not finish:\n\n  {error}\n\n"
            "To finish the run (games that already have a completed deep dive are skipped):\n"
            "  python scripts/si_weekly_job.py --retry\n",
            None, config,
        )
    except Exception as e:
        logger.error("Could not send the error email either: %s", e)


def main() -> int:
    global LABEL
    args = parse_args()
    arm = get_arm(args.arm)
    LABEL = arm.label
    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1

    claude_path = find_claude(config.get("claude", {}).get("path", "")) or ""
    client = OddsClient(config)
    cfbd = CFBDClient(cache_dir=SI_CFBD_CACHE_DIR)
    temp_dir = None
    paths = default_paths() if arm.key == "self_improving" else SIPaths(root=arm.data_dir)
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix=f"cfb-agent-{arm.key.replace('_', '-')}-dry-run-"))
        if paths.db_path.exists():
            shutil.copy(paths.db_path, temp_dir / "cfb_agent.db")
        if paths.picks_dir.exists():
            shutil.copytree(paths.picks_dir, temp_dir / "picks")
        paths = SIPaths(root=temp_dir)
        print(f"\n  DRY RUN — everything goes to {temp_dir}; "
              + ("the email is sent, marked as a rehearsal." if args.send_test_email else "no email will be sent."))

    try:
        if not claude_path:
            raise WeeklyJobError("Could not find the `claude` program. Is Claude Code installed?")
        as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
        skip: set[str] = set()
        if args.retry:
            week = args.week if args.week is not None else current_week(config, as_of or datetime.now().astimezone())
            season = args.season or config.get("season", {}).get("year")
            skip = {g.game_id for g in get_analyzed_games(SPORT, season, week, paths.db_path)
                    if g.pull_timing == "standard"}
            print(f"  RETRY — {len(skip)} game(s) already have a completed deep dive and are skipped.")
        if not args.dry_run and as_of is None and not args.retry:
            # The line path's pick-moment checkpoint: our books plus Pinnacle, in a separate
            # request saved only for the line path (never shown to the deep dives)
            line_week = args.week if args.week is not None else current_week(config)
            line_season = args.season or config.get("season", {}).get("year")
            print(f"  {checkpoint_before_run(client, config, line_week, line_season, 'tue_pull')}")
        if arm.key == "option_b":
            # Pinnacle's prices from the same moment as the run's odds (the checkpoint just taken), for the prompt
            week_b = args.week if args.week is not None else current_week(config, as_of or datetime.now().astimezone())
            season_b = args.season or config.get("season", {}).get("year")
            paths = replace(paths, pinnacle=pinnacle_for_run(client, config, week_b, season_b, "tue_pull", as_of))
            print(f"  Option B: Pinnacle's prices for {len(paths.pinnacle)} game(s) on the board")
        report = run_si_weekly_job(
            config, client, cfbd=cfbd, week=args.week, season=args.season, now=as_of, model=args.model,
            claude_path=claude_path, max_deep_dives=args.max_deep_dives, paths=paths, skip_game_ids=skip,
        )
    except WeeklyJobError as e:
        logger.error("Self-Improving weekly job stopped: %s", e)
        print(f"\nERROR: {e}")
        if not args.dry_run:
            send_error_email(config, str(e))
        return 1
    except Exception as e:
        logger.exception("Self-Improving weekly job crashed")
        if not args.dry_run:
            send_error_email(config, f"Unexpected error — {type(e).__name__}: {e}")
        return 1

    print(f"\n  {LABEL} — Week {report.week}, {report.season}: {report.games_in_scope} games in scope, "
          f"{len(report.deep_dived)} deep dives, {len(report.logged)} pick(s) logged, "
          f"{len(report.passes)} pass(es), {len(report.rejected)} rejected, {report.cfbd_calls} CFBD calls")
    if not args.dry_run:
        try:
            write_exports(SPORT, report.season, arm.db_path, arm.exports_dir)
        except Exception as e:
            logger.warning("CSV exports were not updated: %s", e)

    if args.note and not args.dry_run:
        log_run_note(SPORT, report.season, report.week, args.note, paths.db_path)

    try:
        send_picks_email(
            picks=get_picks(sport=SPORT, season=report.season, week=report.week, db_path=paths.db_path),
            passes=report.passes, sport=SPORT, week=report.week, season=report.season, config=config,
            dry_run=args.dry_run and not args.send_test_email, rejected=report.rejected,
            notes=([args.note] if args.note else [])
            + (["REHEARSAL: these are test picks from a dry run. Nothing was logged."] if args.send_test_email else [])
            + report.notes,
            sections=report.sections, games=report.analyzed, deferrals=report.deferrals, arm_label=LABEL,
            subject_suffix=" — REHEARSAL (not logged)" if args.send_test_email else (" — retry" if args.retry else ""),
        )
    except Exception as e:
        logger.error("Picks were logged but the email could not be sent: %s", e)
        print(f"\nERROR: picks were logged, but the email could not be sent ({e}).")
        print(f"  Send it by hand: python scripts/send_picks_email.py --arm {arm.key} --week {report.week} "
              f"--season {report.season} --sport {SPORT}")
        return 1
    finally:
        if temp_dir is not None:
            print(f"  (Dry-run files kept for inspection in {temp_dir})")

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
