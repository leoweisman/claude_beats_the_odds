#!/usr/bin/env python3
"""
Weekly Job — CFB Betting Analysis Agent

The unattended weekly run (scheduled for Tuesday 11:00 PM Eastern):
refresh rankings and ratings, pull odds, scan the in-scope games, deep
dive EVERY in-scope game with headless Claude (four at a time, up to a
safety cap of 25), log the picks, and email the summary. The scan's
flags are recorded as a label on each pick and pass; they don't decide
which games get a deep dive. Games that have already kicked off are skipped.

If anything stops the run, an error email says what went wrong.

Sign-in for Claude: put the token from `claude setup-token` in a file
named .env in the project folder, on one line:

    CLAUDE_CODE_OAUTH_TOKEN=paste-the-token-here

Usage:
  # The real run (logs picks and sends the email)
  python scripts/weekly_job.py

  # Full rehearsal on a temporary copy of the database; prints the email
  # instead of sending it. Still uses Claude and 3 odds credits.
  python scripts/weekly_job.py --dry-run

  # Cheaper rehearsal: at most two deep dives
  python scripts/weekly_job.py --dry-run --max-deep-dives 2

  # After a failure (e.g. a usage limit): analyze only the games with no completed deep dive
  python scripts/weekly_job.py --retry
"""

import argparse
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.notifier import send_email, send_picks_email
from src.odds_client import OddsClient
from src.game_log import log_run_note
from src.pick_logger import DB_PATH, get_latest_session, get_picks
from src.arms import CONTROL
from src.game_log import get_analyzed_games
from src.weekly_job import SPORT, WeeklyJobError, current_week, run_weekly_job
from src.line_path import checkpoint_before_run

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

ENV_FILE = PROJECT_ROOT / ".env"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the unattended weekly analysis.")
    parser.add_argument("--week", type=int, default=None,
                        help="Week number (default: worked out from season.week_0_start in config.yaml)")
    parser.add_argument("--season", type=int, default=None, help="Season year (default: from config.yaml)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Use a temporary copy of the database and print the email instead of sending it")
    parser.add_argument("--max-deep-dives", type=int, default=None,
                        help="Safety cap on deep dives (default: analysis.deep_dive_cap in config.yaml, or 25)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default: {DEFAULT_MODEL})")
    parser.add_argument("--as-of", default="",
                        help="Dry runs only: act as if it were this time, e.g. 2026-10-08T20:00-04:00 "
                             "(to rehearse a scheduled run on another day)")
    parser.add_argument("--retry", action="store_true",
                        help="After a failure: only analyze games with no completed deep dive this week")
    parser.add_argument("--note", default="",
                        help="A note about this run (e.g. a delayed start), saved in the run_notes table and shown in the email")
    args = parser.parse_args()
    if args.as_of and not args.dry_run:
        parser.error("--as-of can only be used with --dry-run")
    return args


def load_env_file(path: Path = ENV_FILE) -> None:
    """
    Read KEY=VALUE lines from .env into the environment.

    Scheduled jobs don't see your shell's settings, so the Claude sign-in
    token lives in this file. Values already set in the environment win.
    """
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def send_error_email(config: dict, error: str) -> None:
    """Tell the operator the weekly job failed."""
    try:
        send_email(
            "[CFB Control] Weekly job FAILED — no picks were made",
            "The weekly analysis stopped and did not finish:\n\n"
            f"  {error}\n\n"
            "To finish the run (games that already have a completed deep dive are skipped):\n"
            "  python scripts/weekly_job.py --retry\n\n"
            "To rehearse without logging or emailing:\n"
            "  python scripts/weekly_job.py --dry-run --max-deep-dives 2\n",
            None,
            config,
        )
    except Exception as e:  # the log file still has the original error
        logger.error("Could not send the error email either: %s", e)


def print_label_check(report, db_path: Path, picks_dir: Path) -> None:
    """
    Dry runs only: show exactly what was recorded for the scan-flag label,
    read back from the (temporary) database and session file.
    """
    print("\n  SCAN LABEL CHECK (read back from what the run stored)")
    print("  Games the scan flagged:")
    for name in report.flagged or ["(none)"]:
        print(f"    - {name}")
    print("  Flags that matched no in-scope game:")
    for name in report.unmatched_flags or ["(none)"]:
        print(f"    - {name}")

    session = get_latest_session(SPORT, report.week, report.season, picks_dir)
    print("  Deep-dived games as stored in the session record:")
    for game in session["games"]:
        print(f"    - {game['game']}: scan_flagged={game['scan_flagged']}, "
              f"{game['picks']} pick(s), {game['passes']} pass(es)")
    print("  Passes as stored:")
    for item in session["passes"]:
        print(f"    - {item.get('game')} ({item.get('bet_type')}): scan_flagged={item.get('scan_flagged')}")
    new_ids = {p.pick_id for p in report.logged}
    stored = [p for p in get_picks(sport=SPORT, season=report.season, week=report.week, db_path=db_path)
              if p.pick_id in new_ids]
    print("  Picks logged by this run, as stored in the database:")
    for pick in stored:
        print(f"    - {pick.away_team} at {pick.home_team}: {pick.selection} — scan_flagged={pick.scan_flagged}")
    if not stored:
        print("    (this run logged no picks)")


def main() -> int:
    args = parse_args()
    load_env_file()

    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1

    claude_path = find_claude(config.get("claude", {}).get("path", "")) or ""
    client = OddsClient(config)

    # A dry run works on throwaway copies, so nothing real is logged
    temp_dir = db_path = picks_dir = save_dir = None
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-dry-run-"))
        db_path = temp_dir / "cfb_agent.db"
        if DB_PATH.exists():
            shutil.copy(DB_PATH, db_path)
        picks_dir, save_dir = temp_dir / "picks", temp_dir / "deep_dives"
        print("\n  DRY RUN — picks go to a temporary copy of the database; no email will be sent.")

    try:
        if not claude_path:
            raise WeeklyJobError("Could not find the `claude` program. Is Claude Code installed?")
        as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
        if as_of is not None:
            print(f"  Acting as if it were {as_of.isoformat()} (rehearsal).")
        skip = None
        if args.retry:
            week = args.week if args.week is not None else current_week(config, as_of)
            season = args.season or config.get("season", {}).get("year")
            skip = {g.game_id for g in get_analyzed_games(SPORT, season, week, db_path)
                    if g.pull_timing == "standard"}
            print(f"  RETRY — {len(skip)} game(s) already have a completed deep dive and are skipped.")
        if not args.dry_run and as_of is None and not args.retry:
            # The line path's pick-moment checkpoint: our books plus Pinnacle, in a separate
            # request saved only for the line path (never shown to the deep dives)
            line_week = args.week if args.week is not None else current_week(config)
            line_season = args.season or config.get("season", {}).get("year")
            print(f"  {checkpoint_before_run(client, config, line_week, line_season, 'tue_pull')}")
        report = run_weekly_job(
            config,
            client,
            now=as_of,
            week=args.week,
            season=args.season,
            model=args.model,
            claude_path=claude_path,
            max_deep_dives=args.max_deep_dives,
            db_path=db_path,
            picks_dir=picks_dir,
            save_dir=save_dir,
            skip_game_ids=skip,
        )
    except WeeklyJobError as e:
        logger.error("Weekly job stopped: %s", e)
        print(f"\nERROR: {e}")
        if not args.dry_run:
            send_error_email(config, str(e))
        return 1
    except Exception as e:
        logger.exception("Weekly job crashed")
        if not args.dry_run:
            send_error_email(config, f"Unexpected error — {type(e).__name__}: {e}")
        return 1

    print(f"\n  Week {report.week}, {report.season}: {report.games_in_scope} games in scope, "
          f"{len(report.deep_dived)} deep dives, {len(report.logged)} pick(s) logged, "
          f"{len(report.passes)} pass(es), {len(report.rejected)} rejected")
    print(f"  Scan: flagged {len(report.flagged)} game(s), "
          f"{len(report.unmatched_flags)} flag(s) matched no in-scope game"
          f"{'' if report.scan_ok else ' — SCAN LABELS UNKNOWN'}")

    if args.dry_run:
        print_label_check(report, db_path, picks_dir)
    else:
        try:
            write_exports(SPORT, report.season)
        except Exception as e:   # the exports can always be rebuilt with scripts/export_data.py
            logger.warning("CSV exports were not updated: %s", e)
    credits = client.get_remaining_credits()
    if credits is not None:
        print(f"  API credits remaining: {credits}")

    if args.note and not args.dry_run:
        log_run_note(SPORT, report.season, report.week, args.note, db_path)

    try:
        send_picks_email(
            picks=get_picks(sport=SPORT, season=report.season, week=report.week, db_path=db_path),
            passes=report.passes,
            sport=SPORT,
            week=report.week,
            season=report.season,
            config=config,
            dry_run=args.dry_run,
            rejected=report.rejected,
            notes=([args.note] if args.note else []) + report.notes,
            sections=report.sections,
            games=report.analyzed,
            deferrals=report.deferrals,
            arm_label=CONTROL.label,
            subject_suffix=" — retry" if args.retry else "",
        )
    except Exception as e:
        # The picks are already logged; only the email failed
        logger.error("Picks were logged but the email could not be sent: %s", e)
        print(f"\nERROR: picks were logged, but the email could not be sent ({e}).")
        print(f"  Send it by hand: python scripts/send_picks_email.py --week {report.week} "
              f"--season {report.season} --sport {SPORT}")
        return 1
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
