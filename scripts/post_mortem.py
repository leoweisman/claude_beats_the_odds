#!/usr/bin/env python3
"""
Post-Mortem (Results Job) — CFB Betting Analysis Agent

Grades finished picks, records closing lines and CLV, and emails the
post-mortem. Scheduled Sunday 2 AM ET (main run) and Monday 2 AM ET
(--final, only does anything if the week's email hasn't gone out); safe to
run by hand at any time.

Each run:
  - backs up the picks database (keeps the last 8 dated copies)
  - grades whatever has finished and skips anything already graded
  - makes no API calls at all if no pick's game has kicked off
  - sends the post-mortem email once every pick for the week is graded
    and has its closing lines, or on the --final run regardless

There is one results email per week. The Monday scheduled run uses --final. Anything still ungraded then is
listed in the email with the game and the reason; grade it by hand with
scripts/grade_pick.py.

Usage:
  # Normal run
  python scripts/post_mortem.py

  # Last run of the week: send the email even if something is ungraded
  python scripts/post_mortem.py --final

  # See what would happen without changing the database or sending email
  python scripts/post_mortem.py --dry-run

  # Work a week's CLV % out again after a fix (prints before/after; add --dry-run to preview)
  python scripts/post_mortem.py --week 6 --recheck-clv --no-email

  # One week only, re-sending its email (e.g. after grading a game by hand)
  python scripts/post_mortem.py --week 5 --resend

  # Fill in anything missing for an already-sent week (e.g. CLV %) without emailing
  python scripts/post_mortem.py --week 5 --resend --no-email

  # The Self-Improving arm (its own database, results email and markers; scheduled 15 minutes later,
  # reusing the Control's saved closing odds where they cover its picks)
  python scripts/post_mortem.py --arm self_improving
"""

import argparse
import logging
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.breakdown import total_lean_section
from src.config_loader import load_config
from src.exports import write_exports
from src.game_log import get_analyzed_games
from src.notifier import send_email
from src.odds_client import OddsClient
from src.arms import CONTROL, get_arm
from src.line_path import arm_db_paths, email_sections, fill_week, update_arm
from src.pass_outcomes import all_stand_ins, close_passes, decided_passes, get_outcomes, update_pass_path
from src.oddspapi_client import OddsPapiClient
from src.pinnacle_estimate import HISTORY_PATH, estimate_passes, estimate_picks, get_estimates
from src.grading import format_clv_pct
from src.pick_logger import get_picks
from scripts.weekly_job import load_env_file
from src.results_job import (format_pinnacle, mark_post_mortem_sent, pinnacle_summary, post_mortem_sent,
                             run_results_job, summarize)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Grade finished picks, record closing lines and CLV, and email the post-mortem."
    )
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf", "ncaab", "ncaaw"],
                        help="Sport (default: ncaaf)")
    parser.add_argument("--season", type=int, default=None,
                        help="Season year (default: season.year in config.yaml)")
    parser.add_argument("--week", type=int, default=None, help="Only process this week")
    parser.add_argument("--final", action="store_true",
                        help="Last run for the week: send the post-mortem even if some picks are ungraded")
    parser.add_argument("--resend", action="store_true",
                        help="Process weeks whose post-mortem was already sent, and send it again")
    parser.add_argument("--no-email", action="store_true",
                        help="Do the work and save the results, but don't send (or mark as sent) any email")
    parser.add_argument("--dry-run", action="store_true",
                        help="Work on a temporary copy of the database and print the email instead of sending")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"],
                        help="Which arm of the experiment (default: control)")
    parser.add_argument("--recheck-clv", action="store_true",
                        help="Work out a week's CLV %% and Pinnacle numbers again (needs --week; prints before/after)")
    # Kept so the command in older notes still works; closing lines are always fetched
    parser.add_argument("--with-clv", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def send_error_email(config: dict, error: str, label: str = "Control", flag: str = "") -> None:
    """Tell the operator the results job itself failed."""
    try:
        send_email(
            f"[CFB {label}] Results job FAILED",
            "The results job stopped with an error and did not finish:\n\n"
            f"  {error}\n\n"
            "Nothing was lost — it will try again on its next scheduled run. "
            f"To run it by hand:\n  python scripts/post_mortem.py{flag}\n",
            None,
            config,
        )
    except Exception as e:  # the log file still has the original error
        logger.error("Could not send the error email either: %s", e)


def print_recheck(before: dict, after: list, estimates: dict | None = None) -> None:
    """--recheck-clv: each pick's CLV % (book / median / Pinnacle fair) before and after."""
    def three(p) -> str:
        return f"{format_clv_pct(p.clv_pct_same_book):>7} / {format_clv_pct(p.clv_pct_consensus):>7} / {format_pinnacle(p):>6}"
    print("\n  CLV % recheck — book / median / Pinnacle fair")
    for p in sorted(after, key=lambda x: x.commence_time.isoformat() if x.commence_time else ""):
        old = before.get(p.pick_id)
        mark = "" if old is not None and three(old) == three(p) else "  <- changed"
        est = (estimates or {}).get(p.pick_id)
        extra = f"  ({est.label()}, {est.describe()})" if est is not None and p.clv_pct_pinnacle is None else ""
        print(f"    {p.selection[:30]:30s} {three(old) if old else '':>28}  ->  {three(p)}{mark}{extra}")
    week = summarize(after)
    print(f"    Week (weighted by units): CLV % {format_clv_pct(week['clv_pct_same_book'])} at our book / "
          f"{format_clv_pct(week['clv_pct_consensus'])} median; vs. Pinnacle {pinnacle_summary(week) or 'n/a'}")


def results_sections(week: int, season: int, picks: list, config: dict, db_path) -> list:
    """The results email's extra sections: the line path, the benchmark and the fair-total check."""
    sections = email_sections(week, season, picks, config, db_path, CONTROL.db_path)
    lean = total_lean_section(week, get_analyzed_games("ncaaf", season, week, db_path),
                              get_analyzed_games("ncaaf", season, db_path=db_path))
    return sections + ([lean] if lean else [])


def pending_weeks(args, season: int, db_path, results_dir) -> list[int]:
    """The weeks a results run works on: started picks' weeks whose results email isn't out (or --week)."""
    now = datetime.now(timezone.utc)
    weeks = sorted({p.week for p in get_picks(sport=args.sport, season=season, db_path=db_path)
                    if p.commence_time is not None and p.commence_time <= now})
    if args.week is not None:
        weeks = [w for w in weeks if w == args.week]
    elif not args.resend:
        weeks = [w for w in weeks if not post_mortem_sent(args.sport, w, season, results_dir)]
    return weeks


PASS_WINDOW = timedelta(days=14)     # a pass is measured (or tried again) for two weeks after its game


def pass_weeks(args, season: int, db_path, now: datetime | None = None) -> list[int]:
    """
    Weeks with passes still to measure, picks or not (code review #9; the operator's OK, Dec 14, 2026: Week 15,
    2026, Army–Navy only and no picks, was never measured because the job worked only on weeks with picks).
    A week counts while one of its passes, for a game that started in the last two weeks, has no outcome row
    yet, or has a stand-in bet still without its closing value or result.
    """
    now = now or datetime.now(timezone.utc)
    weeks = set()
    started = [g for g in get_analyzed_games(args.sport, season, args.week, db_path)
               if g.commence_time is not None and now - PASS_WINDOW <= g.commence_time <= now]
    for week in sorted({g.week for g in started}):
        rows = {r["pass_id"]: r for r in get_outcomes(season, week, db_path)}
        for record, bet_type, _ in decided_passes(week, season, db_path):
            if record.commence_time is None or not (now - PASS_WINDOW <= record.commence_time <= now):
                continue
            row = rows.get(f"pass:{record.game_id}:{bet_type}:{record.pull_timing}")
            if row is None or (row.get("lean") == "lean" and row.get("book") and
                               (row.get("clv_pct_consensus") is None or row.get("result") is None)):
                weeks.add(week)
                break
    return sorted(weeks)


def line_path_step(args, config: dict, season: int, client, arm, db_path, results_dir,
                   extra_weeks: list[int] = ()) -> list[int]:
    """
    Before grading: make each pending week's line path complete (buying any
    checkpoint the scheduled pulls missed, and the alternate lines both
    arms' picks and passes' stand-in bets need; the files are shared, so the
    Self-Improving run 15 minutes later normally buys nothing) and work out
    this arm's path rows, for picks and for passes. A dry run only estimates
    what would be bought. Never stops the results job. Returns the weeks.
    """
    if args.sport != "ncaaf":
        return []
    now = datetime.now(timezone.utc)
    weeks = sorted(set(pending_weeks(args, season, db_path, results_dir)) | set(extra_weeks))
    for week in weeks:
        try:
            extra = all_stand_ins(week, season, config, arm_db_paths())
            fill = fill_week(client, config, week, season, arm_db_paths(), now=now, estimate=args.dry_run,
                             extra=extra)
            for message in fill.messages:
                print(f"  Line path, Week {week}: {message}")
            if fill.estimated_credits:
                print(f"  Line path, Week {week}: {'would use' if args.dry_run else 'used'} about "
                      f"{fill.estimated_credits} credits")
            update_arm(week, season, config, db_path)
            update_pass_path(week, season, config, db_path)
        except Exception as e:
            logger.warning("Line path for Week %d not completed (%s: %s); the results job carries on.",
                           week, type(e).__name__, e)
    return weeks


def pass_outcomes_step(args, config: dict, season: int, client, arm, db_path, weeks: list[int]) -> None:
    """
    After grading (closing lines and scores are in): what each pass's lean
    would have been worth (src/pass_outcomes.py), buying any closing alternate
    lines its stand-in bet needs. A dry run only estimates. Never stops the
    results job.
    """
    for week in weeks:
        try:
            report = close_passes(client, config, week, season, db_path, deep_dives_dir=arm.deep_dives_dir,
                                  estimate=args.dry_run)
            for message in report.messages:
                print(f"  Pass outcomes, Week {week}: {message}")
            if report.stored:
                print(f"  Pass outcomes, Week {week}: {report.stored} pass(es) measured")
        except Exception as e:
            logger.warning("Pass outcomes for Week %d not worked out (%s: %s); the results job carries on.",
                           week, type(e).__name__, e)


def estimate_step(args, config: dict, season: int, oddspapi, arm, db_path, weeks: list[int]) -> None:
    """
    After the passes are measured: an estimated Pinnacle fair figure for each NM pass's stand-in bet
    (src/pinnacle_estimate.py; the picks' are done as the email is built). Never stops the results job.
    """
    for week in weeks:
        try:
            new = estimate_passes(week, season, config, db_path, oddspapi=oddspapi, deep_dives_dir=arm.deep_dives_dir)
            done = [e for e in new if e.clv_pct is not None]
            if new:
                print(f"  Pinnacle estimates, Week {week}: {len(done)} of {len(new)} NM pass(es) estimated")
        except Exception as e:
            logger.warning("Pinnacle estimates for Week %d's passes not worked out (%s: %s); the results job "
                           "carries on.", week, type(e).__name__, e)


def main() -> int:
    args = parse_args()
    load_env_file()                      # the OddsPapi key, for the rare estimate whose game Pinnacle took down

    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1

    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year
    if args.recheck_clv and args.week is None:
        print("\nERROR: --recheck-clv needs --week (e.g. --week 6).")
        return 1
    client = OddsClient(config)
    oddspapi = OddsPapiClient()
    estimates_on = args.sport == "ncaaf" and HISTORY_PATH.exists()
    if args.sport == "ncaaf" and not estimates_on:
        logger.warning("No past-results file at %s, so NM Pinnacle figures are not estimated. Build it with: "
                       "python scripts/pinnacle_estimate.py --build-history", HISTORY_PATH)
    arm = get_arm(args.arm)
    flag = "" if arm.is_control else f" --arm {arm.key}"

    # The Control keeps its original folders (None = the defaults); the Self-Improving arm uses its own
    temp_dir = None
    db_path = results_dir = backup_dir = picks_dir = None
    if not arm.is_control:
        db_path, results_dir, backup_dir, picks_dir = arm.db_path, arm.results_dir, arm.backups_dir, arm.picks_dir
    if args.dry_run:
        # A dry run works on a throwaway copy, so the real database is never touched
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-dry-run-"))
        real_db, real_results = arm.db_path, arm.results_dir
        db_path = temp_dir / "cfb_agent.db"
        if real_db.exists():
            shutil.copy(real_db, db_path)
        results_dir, backup_dir = temp_dir / "results", temp_dir / "backups"
        # Carry over the "already sent" markers so the dry run sees the true state
        results_dir.mkdir()
        for marker in real_results.glob("*_postmortem_sent.json"):
            shutil.copy(marker, results_dir / marker.name)
        print(f"\n  DRY RUN ({arm.label}) — using a temporary copy of the database; no email will be sent.")

    before = {p.pick_id: p for p in get_picks(sport=args.sport, season=season, week=args.week, db_path=db_path)} \
        if args.recheck_clv else {}
    passes_due = pass_weeks(args, season, db_path) if args.sport == "ncaaf" else []
    weeks = line_path_step(args, config, season, client, arm, db_path, results_dir, passes_due)
    try:
        report = run_results_job(
            sport=args.sport,
            season=season,
            client=client,
            config=config,
            final=args.final,
            only_week=args.week,
            resend=args.resend,
            db_path=db_path,
            results_dir=results_dir,
            backup_dir=backup_dir,
            picks_dir=picks_dir,
            arm_label=arm.label,
            show_scan=arm.is_control,
            reuse_saved_closing=not arm.is_control,
            recheck_clv=args.recheck_clv,
            extra_sections=(lambda week, picks: results_sections(week, season, picks, config, db_path))
            if args.sport == "ncaaf" else None,
            pinnacle_estimates=(lambda picks: estimate_picks(picks, db_path, oddspapi=oddspapi))
            if estimates_on else None,
        )
    except Exception as e:
        logger.exception("Results job failed")
        if not args.dry_run:
            send_error_email(config, f"{type(e).__name__}: {e}", arm.label, flag)
        return 1

    if args.sport == "ncaaf":
        pass_outcomes_step(args, config, season, client, arm, db_path, weeks)
        if estimates_on:
            estimate_step(args, config, season, oddspapi, arm, db_path, weeks)

    if report.backup_path and not args.dry_run:
        print(f"\n  Database backed up to {report.backup_path}")
    if report.message:
        print(f"\n  {report.message}")

    if args.recheck_clv:
        after = get_picks(sport=args.sport, season=season, week=args.week, db_path=db_path)
        estimates = estimate_picks(after, db_path, oddspapi=oddspapi) if estimates_on else None
        print_recheck(before, after, estimates)

    credits = client.get_remaining_credits()
    if credits is not None:
        print(f"  API credits remaining: {credits}")

    for week in report.weeks:
        summary = summarize(week.picks)
        print(f"\n  Week {week.week}: {summary['graded']} of {summary['picks']} pick(s) graded, "
              f"record {summary['record']}, {summary['pnl']:+.2f}u")
        for flag in week.flags:
            print(f"    ! {flag}")

        if week.email is None:
            print("    Post-mortem email not due yet (waiting for the remaining games).")
            continue

        subject, text_body, html_body = week.email
        if args.dry_run:
            print(f"\n{'='*60}\n  DRY RUN — Email Preview\n  Subject: {subject}\n{'='*60}")
            print(text_body)
            continue
        if args.no_email:
            print(f"    Post-mortem ready but not sent (--no-email): {subject}")
            continue

        try:
            sent = send_email(subject, text_body, html_body, config)
        except Exception as e:
            logger.error("Post-mortem email for week %d was not sent: %s", week.week, e)
            print(f"    ERROR: the post-mortem email could not be sent ({e}). It will be retried next run.")
            continue
        if sent:
            mark_post_mortem_sent(args.sport, week.week, season, summary, results_dir)
            print(f"    Post-mortem email sent: {subject}")
        else:
            print("    Email is disabled in config.yaml, so the post-mortem was not sent.")

    if not args.dry_run:
        try:
            picks_csv, games_csv = write_exports(args.sport, season, db_path,
                                                 None if arm.is_control else arm.exports_dir)
            print(f"\n  CSV exports updated: {picks_csv.name}, {games_csv.name}")
        except Exception as e:   # the exports can always be rebuilt with scripts/export_data.py
            logger.warning("CSV exports were not updated: %s", e)

    if temp_dir is not None:
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
