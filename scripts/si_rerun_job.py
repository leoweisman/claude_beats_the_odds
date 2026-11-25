#!/usr/bin/env python3
"""
Self-Improving Re-run Job — CFB Betting Analysis Agent

From Week 10, 2026, a Self-Improving deep dive that defers a bet type
chooses when to look again (see src/self_improving/reruns.py). This job is
scheduled every 15 minutes (:00, :15, :30, :45). Each time it:

  - does nothing at all (no API calls, no email) if no re-run is due;
  - otherwise takes the line path's checkpoint for this moment (never shown
    to the deep dive), pulls fresh odds, and re-runs the deep dive on every
    deferred bet type that is due, side by side, each seeing how our books'
    lines moved at the week's earlier checkpoints;
  - logs the picks and emails "[CFB Self-Improving] Agent Picks — ... —
    Re-run Thu Nov 5, 8:15 PM ET" (one email per re-run time);
  - a bet type moved to a later time goes back on the schedule (the email
    says when); one it is too late for (90 minutes before kickoff) is a pass.

If the Mac was asleep at the chosen time, launchd starts this job when it
wakes, so the re-run happens then.

Usage:
  python scripts/si_rerun_job.py                 # run whatever is due
  python scripts/si_rerun_job.py --show          # list this season's re-runs and their status
  python scripts/si_rerun_job.py --dry-run --as-of 2026-11-05T20:15-05:00
                                                 # rehearse on temporary copies (prints the email)
  python scripts/si_rerun_job.py --dry-run --as-of 2026-11-05T20:15-05:00 --root /tmp/cfb-agent-si-dry-run-xxxx
                                                 # rehearse the re-runs a Tuesday dry run scheduled
                                                 # (its temporary folder, which si_weekly_job.py prints)
"""

import argparse
import logging
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.arms import SELF_IMPROVING, SI_CFBD_CACHE_DIR, get_arm
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.line_path import arm_db_paths, checkpoint_before_run, our_books_boards
from src.notifier import send_email, send_picks_email
from src.odds_client import OddsClient
from src.option_b import pinnacle_for_run
from src.self_improving.reruns import all_items, claim_due, format_et, release_failed, slot_label
from src.self_improving.weekly import SIPaths, default_paths, run_si_rerun_batch
from src.weekly_job import SPORT

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

LABEL = SELF_IMPROVING.label


def show(paths: SIPaths) -> None:
    items = sorted(all_items(paths.root), key=lambda i: (i["week"], i["rerun_at"]))
    if not items:
        print("\n  No Self-Improving re-runs have been scheduled.")
        return
    print()
    for i in items:
        line = (f"  Week {i['week']}  {i['rerun_at_text']:<24} {i['status']:<9} {i['game']} "
                f"({i['bet_type'].capitalize()}, look {i.get('attempt', 1)})")
        if i.get("result"):
            line += f" -> {i['result']}"
        print(line)
        if i.get("time_note"):
            print(f"      {i['time_note']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Self-Improving deferral re-runs that are due.")
    parser.add_argument("--show", action="store_true", help="List the re-runs and their status, then stop")
    parser.add_argument("--dry-run", action="store_true", help="Work on temporary copies; print the email")
    parser.add_argument("--as-of", default="", help="Dry runs only: act as if it were this time (ISO format)")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--arm", default="self_improving", choices=["self_improving", "option_b"],
                        help="self_improving (default), or option_b: the Option B test arm's re-runs")
    parser.add_argument("--root", default="", help="Dry runs only: copy this Self-Improving data folder (e.g. a "
                                                     "Tuesday dry run's temporary folder) instead of the real one")
    args = parser.parse_args()
    if (args.as_of or args.root) and not args.dry_run:
        parser.error("--as-of and --root can only be used with --dry-run")

    global LABEL
    arm = get_arm(args.arm)
    LABEL = arm.label
    if args.root:
        paths = SIPaths(root=Path(args.root))
    else:
        paths = default_paths() if arm.key == "self_improving" else SIPaths(root=arm.data_dir)
    if args.show:
        show(paths)
        return 0

    now = datetime.fromisoformat(args.as_of) if args.as_of else datetime.now(timezone.utc)
    temp_dir = None
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-si-rerun-dry-run-"))
        for name in ("cfb_agent.db", "rankings.json"):
            if (paths.root / name).exists():
                shutil.copy(paths.root / name, temp_dir / name)
        for name in ("picks", "odds_snapshots", "reruns"):
            if (paths.root / name).exists():
                shutil.copytree(paths.root / name, temp_dir / name)
        paths = SIPaths(root=temp_dir)
        print(f"\n  DRY RUN — everything goes to {temp_dir}; no email will be sent.")

    due, missed = claim_due(paths.root, now)
    if not due and not missed:
        print(f"  {now.astimezone().strftime('%Y-%m-%d %H:%M')}: no {LABEL} re-run is due.")
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return 0

    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        for item in due:
            release_failed(paths.root, item, str(e), now)
        return 1
    client = OddsClient(config)
    claude_path = find_claude(config.get("claude", {}).get("path", "")) or ""
    label = slot_label(now)
    status = 0

    weeks = sorted({(i["week"], i["season"]) for i in due + missed})
    for week, season in weeks:
        week_due = [i for i in due if (i["week"], i["season"]) == (week, season)]
        week_missed = [i for i in missed if (i["week"], i["season"]) == (week, season)]
        if week_due and not args.dry_run:
            # The re-run's pick-moment checkpoint (with Pinnacle; never shown to the deep dive)
            print(f"  {checkpoint_before_run(client, config, week, season, label, now)}")
        week_paths = paths
        if week_due and arm.key == "option_b":
            # Pinnacle's prices from the re-run's own checkpoint (the same moment as its odds), for the prompt
            week_paths = replace(paths, pinnacle=pinnacle_for_run(client, config, week, season, label, now))
        boards = our_books_boards(week, season, config, before=now, db_paths=arm_db_paths()) if week_due else []
        try:
            report = run_si_rerun_batch(
                config, client, week_due, label, cfbd=CFBDClient(cache_dir=SI_CFBD_CACHE_DIR),
                now=now if args.as_of else None, model=args.model, claude_path=claude_path, paths=week_paths,
                earlier_pulls=boards, missed=week_missed,
            )
        except Exception as e:
            logger.exception("Self-Improving re-run failed")
            message = f"{type(e).__name__}: {e}"
            print(f"\nERROR: {message}")
            again = [release_failed(paths.root, item, message, datetime.now(timezone.utc)) for item in week_due]
            if not args.dry_run:
                try:
                    send_email(f"[CFB {LABEL}] Re-run FAILED (Week {week})",
                               f"The {LABEL} re-run at {format_et(now)} stopped with an error:\n\n  {message}\n\n"
                               + ("It will be tried again at the next quarter hour.\n" if any(again) else
                                  "It has now failed twice, so those decisions were left undecided (passes).\n")
                               + "\nTo see the schedule:\n  python scripts/si_rerun_job.py --show\n", None, config)
                except Exception as mail_error:
                    logger.error("Could not send the error email either: %s", mail_error)
            status = 1
            continue

        print(f"\n  {LABEL} — Week {week} re-run: {len(week_due)} due, {len(week_missed)} too late, "
              f"{len(report.logged)} pick(s) logged, {len(report.passes)} pass(es), "
              f"{len(report.deferrals)} moved")
        if not args.dry_run:
            try:
                write_exports(SPORT, season, arm.db_path, arm.exports_dir)
            except Exception as e:
                logger.warning("CSV exports were not updated: %s", e)
        try:
            send_picks_email(
                picks=report.picks, passes=report.passes, sport=SPORT, week=week, season=season, config=config,
                dry_run=args.dry_run, rejected=report.rejected, notes=report.notes, sections=report.sections,
                games=report.analyzed, deferrals=report.deferrals, arm_label=LABEL,
                subject_suffix=f" — Re-run {format_et(now)}", no_picks_text="No picks from this re-run.",
            )
        except Exception as e:
            logger.error("Re-run picks were logged but the email could not be sent: %s", e)
            print(f"\nERROR: picks were logged, but the email could not be sent ({e}).")
            status = 1
    print("\nDone.")
    return status


if __name__ == "__main__":
    sys.exit(main())
