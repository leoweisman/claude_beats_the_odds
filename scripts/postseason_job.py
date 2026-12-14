#!/usr/bin/env python3
"""
Postseason Job — CFB Betting Analysis Agent (bowls and the College Football Playoff, from the 2026 postseason)

The nightly postseason run for the Self-Improving arm or the Option B test (the Control is paused): a deep dive
on every bowl that kicks off within the next 4 days, and every CFP game from its round's run date on (first
round Dec 13, quarterfinals Dec 20, semifinals Jan 2, title game Jan 16), each analyzed once. Same deferral and
re-run rules as the regular season, with a CFP game's re-run allowed to move twice; lessons frozen at Week 15.
Does nothing (no deep dives, no email) when no game is due. Scheduled 11:00 PM (Self-Improving) and 11:01 PM
(Option B) every night; see src/postseason.py.

Usage:
  python scripts/postseason_job.py                                   # the Self-Improving arm's run
  python scripts/postseason_job.py --arm option_b                    # the Option B test's run (a minute later)
  python scripts/postseason_job.py --dry-run --max-deep-dives 1      # rehearsal: a temporary copy, email printed
  python scripts/postseason_job.py --dry-run --as-of 2026-12-14T23:00-05:00 --list-only   # what a night would analyze
"""

import argparse
import logging
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src import postseason as post
from src.arms import SI_CFBD_CACHE_DIR, get_arm
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.exports import write_exports
from src.game_log import get_analyzed_games, log_run_note
from src.line_path import arm_db_paths, take_live_checkpoint
from src.notifier import send_email, send_picks_email
from src.odds_client import OddsClient
from src.option_b import pinnacle_for_run
from src.self_improving.weekly import SIPaths, default_paths, run_si_weekly_job
from src.weekly_job import SPORT, WeeklyJobError, current_week

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the postseason (bowl and CFP) deep dives for one arm.")
    parser.add_argument("--arm", default="self_improving", choices=["self_improving", "option_b"])
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Work in a temporary copy and print the email")
    parser.add_argument("--as-of", default="", help="Dry runs only: act as if it were this time (ISO format)")
    parser.add_argument("--list-only", action="store_true", help="Only list the games this run would analyze (3 credits)")
    parser.add_argument("--include-cfp-now", action="store_true",
                        help="Also analyze every CFP game whose matchup is set, whatever its round's run date")
    parser.add_argument("--horizon-hours", type=float, default=96.0, help="Bowls kicking off within this many hours")
    parser.add_argument("--max-deep-dives", type=int, default=None)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--note", default="", help="A note about this run, saved in run_notes and shown in the email")
    args = parser.parse_args()
    if args.as_of and not args.dry_run and not args.list_only:
        parser.error("--as-of can only be used with --dry-run or --list-only")
    return args


def due_weeks(espn_games: list[dict], now: datetime, run: "post.PostseasonRun", config: dict) -> set[int]:
    """The weeks of the postseason games due now, from ESPN's schedule (to take each week's checkpoint)."""
    weeks = set()
    today = now.date()
    for e in espn_games:
        cat = post.category_of(e.get("notes", []), e.get("game_type", ""))
        kickoff = e.get("kickoff")
        if cat not in ("bowl", "cfp") or not isinstance(kickoff, datetime) or kickoff - now < post.MIN_LEAD:
            continue
        rnd = post.cfp_round(e.get("notes", []))
        due = (kickoff - now <= run.horizon) if cat == "bowl" else \
            (run.include_cfp_now or (rnd in run.cfp_dates and today >= run.cfp_dates[rnd]))
        if due:
            weeks.add(current_week(config, kickoff))
    return weeks


def main() -> int:
    args = parse_args()
    arm = get_arm(args.arm)
    label_name = arm.label
    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1
    season = args.season or config.get("season", {}).get("year")
    claude_path = find_claude(config.get("claude", {}).get("path", "")) or ""
    client = OddsClient(config)
    cfbd = CFBDClient(cache_dir=SI_CFBD_CACHE_DIR)
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else None
    now = as_of or datetime.now(timezone.utc)
    paths = default_paths() if arm.key == "self_improving" else SIPaths(root=arm.data_dir)

    espn = post.postseason_schedule(now, save_dir=False if (args.dry_run or args.list_only) else None)
    analyzed = {g.game_id for g in get_analyzed_games(SPORT, season, None, paths.db_path)}
    run = post.PostseasonRun(label=post.postseason_label(now), espn_games=espn, analyzed=analyzed,
                             include_cfp_now=args.include_cfp_now, horizon=timedelta(hours=args.horizon_hours))

    if args.list_only:
        board = client.fetch_odds(SPORT, save_snapshot=False)
        sel = run.select(board, now)
        print(f"\n  {label_name} postseason run as of {now.astimezone(post.EASTERN):%a %b %-d %-I:%M %p} ET "
              f"would analyze {len(sel.games)} game(s):")
        for g in sel.games:
            p = sel.info[g["id"]]
            print(f"    {post.run_timing_text(p.kickoff, now):28} {g['away_team']} at {g['home_team']} — "
                  f"{p.category.upper()} {p.cfp_round} {p.name}")
        for w in sel.waiting:
            print(f"    (waiting) {w}")
        return 0

    temp_dir = None
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix=f"cfb-agent-postseason-{arm.key.replace('_', '-')}-dry-run-"))
        if paths.db_path.exists():
            shutil.copy(paths.db_path, temp_dir / "cfb_agent.db")
        if paths.picks_dir.exists():
            shutil.copytree(paths.picks_dir, temp_dir / "picks")
        paths = SIPaths(root=temp_dir)
        print(f"\n  DRY RUN — everything goes to {temp_dir}; no email will be sent.")

    try:
        if not claude_path:
            raise WeeklyJobError("Could not find the `claude` program. Is Claude Code installed?")
        weeks = due_weeks(espn, now, run, config)
        if not args.dry_run:
            # Each due week's pick-moment checkpoint (our books plus Pinnacle; never shown to the Self-Improving
            # deep dives): Option B, a minute later, copies the Self-Improving run's under its own label
            for week in sorted(weeks):
                msg = take_live_checkpoint(client, config, week, season, run.label, arm_db_paths(), now,
                                           games=lambda board: [g["id"] for g in run.select(board, now).games])
                print(f"  {msg}")
        if arm.key == "option_b":
            tables: dict[str, str] = {}
            for week in sorted(weeks) or [current_week(config, now)]:
                tables.update(pinnacle_for_run(client, config, week, season, run.label, as_of))
            paths = replace(paths, pinnacle=tables)
            print(f"  Option B: Pinnacle's prices for {len(tables)} game(s) on the board")
        report = run_si_weekly_job(config, client, cfbd=cfbd, season=season, now=as_of, model=args.model,
                                   claude_path=claude_path, max_deep_dives=args.max_deep_dives, paths=paths,
                                   postseason=run)
    except WeeklyJobError as e:
        logger.error("Postseason job stopped: %s", e)
        print(f"\nERROR: {e}")
        if not args.dry_run:
            try:
                send_email(f"[CFB {label_name}] Postseason run FAILED — no picks were made",
                           f"The {label_name} postseason run stopped:\n\n  {e}\n\nRun it again by hand:\n"
                           f"  python scripts/postseason_job.py --arm {arm.key}\n", None, config)
            except Exception as mail_error:
                logger.error("Could not send the error email either: %s", mail_error)
        return 1

    print(f"\n  {label_name} — postseason run {run.label}: {report.games_in_scope} game(s) due, "
          f"{len(report.deep_dived)} deep dives, {len(report.logged)} pick(s) logged, {len(report.passes)} pass(es), "
          f"{len(report.deferrals)} deferred, {len(report.rejected)} rejected, {report.cfbd_calls} CFBD calls")
    for n in report.notes:
        if "waiting" in n.lower() or "analyzed from" in n:
            print(f"    {n}")
    if report.nothing_to_do:
        print("  Nothing was due, so no email was sent.")
        return 0
    if not args.dry_run:
        try:
            write_exports(SPORT, season, arm.db_path, arm.exports_dir)
        except Exception as e:
            logger.warning("CSV exports were not updated: %s", e)
        if args.note:
            log_run_note(SPORT, season, report.week, args.note, paths.db_path)
    stamp = now.astimezone(post.EASTERN)
    try:
        send_picks_email(
            picks=report.logged, passes=report.passes, sport=SPORT, week=report.week, season=season, config=config,
            dry_run=args.dry_run, rejected=report.rejected, notes=([args.note] if args.note else []) + report.notes,
            sections=report.sections, games=report.analyzed, deferrals=report.deferrals, arm_label=label_name,
            subject_suffix=f" — Postseason run {stamp:%a %b %-d}, {stamp.strftime('%I:%M %p').lstrip('0')} ET",
        )
    except Exception as e:
        logger.error("Picks were logged but the email could not be sent: %s", e)
        print(f"\nERROR: picks were logged, but the email could not be sent ({e}).")
        return 1
    finally:
        if temp_dir is not None:
            print(f"  (Dry-run files kept for inspection in {temp_dir})")
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
