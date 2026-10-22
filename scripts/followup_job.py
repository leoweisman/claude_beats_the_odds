#!/usr/bin/env python3
"""
Thursday Follow-up — CFB Betting Analysis Agent

A second look at decisions the Tuesday run deferred (player availability
or weather news expected by Thursday). Scheduled Thursday 9:00 PM ET (after the SEC and Big Ten 8 PM availability-report deadline).

  - If nothing was deferred on Tuesday, it stops at once: no API calls,
    no Claude, no email.
  - Otherwise it pulls fresh odds (3 credits), re-runs the deep dive on
    each game with a deferred decision, logs the picks without
    confirmation (pull timing 'followup'), and emails a short picks email
    with "— Thursday follow-up" in the subject.

Usage:
  # Normal run (what the schedule does)
  python scripts/followup_job.py

  # Rehearsal on temporary copies of the database and session files, email printed
  python scripts/followup_job.py --dry-run

  # Run again after a failure (picks already logged are not logged twice)
  python scripts/followup_job.py --rerun
"""

import argparse
import logging
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.followup_job import run_followup_job
from src.notifier import send_email, send_picks_email
from src.odds_client import OddsClient
from src.pick_logger import DB_PATH, PICKS_DIR
from src.line_path import checkpoint_before_run, followup_will_run
from src.weekly_job import SPORT, WeeklyJobError, current_week

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Second look at decisions deferred in the Tuesday run.")
    parser.add_argument("--week", type=int, default=None, help="Week number (default: worked out from config)")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Use temporary copies of the database and session files; print the email")
    parser.add_argument("--rerun", action="store_true", help="Run even if this week's follow-up already ran")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default: {DEFAULT_MODEL})")
    parser.add_argument("--as-of", default="", help="Dry runs only: act as if it were this time (ISO format)")
    args = parser.parse_args()
    if args.as_of and not args.dry_run:
        parser.error("--as-of can only be used with --dry-run")
    return args


def send_error_email(config: dict, error: str) -> None:
    """Tell the operator the follow-up itself failed."""
    try:
        send_email(
            "[CFB Control] Thursday follow-up FAILED",
            "The Thursday follow-up on deferred decisions stopped with an error:\n\n"
            f"  {error}\n\n"
            "To try again by hand:\n  python scripts/followup_job.py --rerun\n",
            None,
            config,
        )
    except Exception as e:
        logger.error("Could not send the error email either: %s", e)


def main() -> int:
    args = parse_args()
    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1

    client = OddsClient(config)
    temp_dir = db_path = picks_dir = save_dir = None
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-followup-dry-run-"))
        db_path = temp_dir / "cfb_agent.db"
        if DB_PATH.exists():
            shutil.copy(DB_PATH, db_path)
        picks_dir, save_dir = temp_dir / "picks", temp_dir / "deep_dives"
        picks_dir.mkdir()
        for session_file in PICKS_DIR.glob("*_sessions.json"):
            shutil.copy(session_file, picks_dir / session_file.name)
        print("\n  DRY RUN — temporary copies of the database and session files; no email will be sent.")

    try:
        as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
        claude_path = find_claude(config.get("claude", {}).get("path", "")) or ""
        if not args.dry_run and as_of is None:
            line_week = args.week if args.week is not None else current_week(config)
            line_season = args.season or config.get("season", {}).get("year")
            if followup_will_run(line_week, line_season):
                # The line path's pick-moment checkpoint for follow-up picks (never shown to the deep dives)
                print(f"  {checkpoint_before_run(client, config, line_week, line_season, 'thu_pull')}")
        report = run_followup_job(
            config, client, week=args.week, season=args.season, now=as_of, model=args.model,
            claude_path=claude_path, db_path=db_path, picks_dir=picks_dir, save_dir=save_dir, rerun=args.rerun,
        )
    except WeeklyJobError as e:
        logger.error("Follow-up stopped: %s", e)
        print(f"\nERROR: {e}")
        if not args.dry_run:
            send_error_email(config, str(e))
        return 1
    except Exception as e:
        logger.exception("Follow-up crashed")
        if not args.dry_run:
            send_error_email(config, f"Unexpected error — {type(e).__name__}: {e}")
        return 1

    if report.nothing_to_do:
        print(f"\n  {report.message}")
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return 0

    print(f"\n  Week {report.week} follow-up: {len(report.deferrals)} deferred decision(s), "
          f"{len(report.deep_dived)} deep dive(s), {len(report.logged)} pick(s) logged, "
          f"{len(report.passes)} pass(es), {len(report.rejected)} rejected")
    credits = client.get_remaining_credits()
    if credits is not None:
        print(f"  API credits remaining: {credits}")
    if not args.dry_run:
        try:
            write_exports(SPORT, report.season)
        except Exception as e:
            logger.warning("CSV exports were not updated: %s", e)

    try:
        send_picks_email(
            picks=report.picks,
            passes=report.passes,
            sport=SPORT,
            week=report.week,
            season=report.season,
            config=config,
            dry_run=args.dry_run,
            rejected=report.rejected,
            notes=report.notes,
            sections=report.sections,
            games=report.analyzed,
            subject_suffix=" — Thursday follow-up",
            no_picks_text="No picks from this follow-up.",
            arm_label="Control",
        )
    except Exception as e:
        logger.error("Follow-up picks were logged but the email could not be sent: %s", e)
        print(f"\nERROR: picks were logged, but the email could not be sent ({e}).")
        print(f"  Send it by hand: python scripts/send_picks_email.py --week {report.week} "
              f"--season {report.season} --sport {SPORT} --followup")
        return 1
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
