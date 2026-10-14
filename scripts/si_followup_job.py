#!/usr/bin/env python3
"""
Self-Improving Thursday Follow-up — CFB Betting Analysis Agent

A second look at what the Self-Improving Tuesday run deferred (scheduled
Thursday 8:00 PM ET, alongside the Control's). Does nothing at all — no API
calls, no Claude, no email — if nothing was deferred. Otherwise pulls fresh
odds, rebuilds the data pack, shows Sunday → Tuesday → Thursday line
movement, re-runs the deep dive on only the deferred bet types, logs, and
emails "[CFB Self-Improving] Agent Picks — ... — Thursday follow-up".

Usage:
  python scripts/si_followup_job.py
  python scripts/si_followup_job.py --dry-run
  python scripts/si_followup_job.py --rerun        # after a failure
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
from src.arms import SELF_IMPROVING, SI_CFBD_CACHE_DIR
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.notifier import send_email, send_picks_email
from src.odds_client import OddsClient
from src.self_improving.weekly import SIPaths, default_paths, run_si_followup_job
from src.line_path import checkpoint_before_run, followup_will_run
from src.weekly_job import SPORT, WeeklyJobError, current_week

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

LABEL = SELF_IMPROVING.label


def main() -> int:
    parser = argparse.ArgumentParser(description="Self-Improving follow-up on Tuesday's deferred decisions.")
    parser.add_argument("--week", type=int, default=None)
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Work on temporary copies; print the email")
    parser.add_argument("--rerun", action="store_true", help="Run even if this week's follow-up already ran")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--as-of", default="", help="Dry runs only: act as if it were this time (ISO format)")
    args = parser.parse_args()
    if args.as_of and not args.dry_run:
        parser.error("--as-of can only be used with --dry-run")

    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1

    paths = default_paths()
    temp_dir = None
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-si-followup-dry-run-"))
        for name in ("cfb_agent.db", "rankings.json"):
            if (paths.root / name).exists():
                shutil.copy(paths.root / name, temp_dir / name)
        for name in ("picks", "odds_snapshots"):
            if (paths.root / name).exists():
                shutil.copytree(paths.root / name, temp_dir / name)
        paths = SIPaths(root=temp_dir)
        print(f"\n  DRY RUN — everything goes to {temp_dir}; no email will be sent.")

    client = OddsClient(config)
    if not args.dry_run and not args.as_of:
        line_week = args.week if args.week is not None else current_week(config)
        line_season = args.season or config.get("season", {}).get("year")
        if followup_will_run(line_week, line_season):
            # The line path's pick-moment checkpoint for follow-up picks (never shown to the deep dives)
            print(f"  {checkpoint_before_run(client, config, line_week, line_season, 'thu_pull')}")
    try:
        report = run_si_followup_job(
            config, client, cfbd=CFBDClient(cache_dir=SI_CFBD_CACHE_DIR), week=args.week,
            season=args.season, now=datetime.fromisoformat(args.as_of) if args.as_of else None, model=args.model,
            claude_path=find_claude(config.get("claude", {}).get("path", "")) or "", paths=paths, rerun=args.rerun,
        )
    except Exception as e:
        logger.exception("Self-Improving follow-up failed")
        message = str(e) if isinstance(e, WeeklyJobError) else f"Unexpected error — {type(e).__name__}: {e}"
        print(f"\nERROR: {message}")
        if not args.dry_run:
            try:
                send_email(f"[CFB {LABEL}] Thursday follow-up FAILED",
                           f"The {LABEL} Thursday follow-up stopped with an error:\n\n  {message}\n\n"
                           "To try again by hand:\n  python scripts/si_followup_job.py --rerun\n", None, config)
            except Exception as mail_error:
                logger.error("Could not send the error email either: %s", mail_error)
        return 1

    if report.nothing_to_do:
        print(f"\n  {report.message}")
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return 0

    print(f"\n  {LABEL} — Week {report.week} follow-up: {len(report.deferrals)} deferred decision(s), "
          f"{len(report.deep_dived)} deep dive(s), {len(report.logged)} pick(s) logged, {len(report.passes)} pass(es)")
    if not args.dry_run:
        try:
            write_exports(SPORT, report.season, SELF_IMPROVING.db_path, SELF_IMPROVING.exports_dir)
        except Exception as e:
            logger.warning("CSV exports were not updated: %s", e)
    try:
        send_picks_email(
            picks=report.picks, passes=report.passes, sport=SPORT, week=report.week, season=report.season,
            config=config, dry_run=args.dry_run, rejected=report.rejected, notes=report.notes,
            sections=report.sections, games=report.analyzed, subject_suffix=" — Thursday follow-up",
            no_picks_text="No picks from this follow-up.", arm_label=LABEL,
        )
    except Exception as e:
        logger.error("Follow-up picks were logged but the email could not be sent: %s", e)
        print(f"\nERROR: picks were logged, but the email could not be sent ({e}).")
        return 1
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
