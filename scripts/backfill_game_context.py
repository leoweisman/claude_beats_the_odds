#!/usr/bin/env python3
"""
Backfill Game Context — CFB Betting Analysis Agent

Records analyzed-game rows for a week that was run before the
analyzed-games table existed (Week 5, 2026), using only what that run
actually had: its odds snapshot, the rankings and SP+ copies saved that
day, its deep-dive transcripts (for the model), and its session record
(scan labels, picks and passes). Conferences and neutral-site details
come from ESPN's schedule for those dates (free).

Fair lines are left blank: those deep dives were run before the prompt
asked for one, and they are not re-run.

Nothing about any pick is changed. Rows already recorded are left alone.
Closing lines and final scores are then filled in by the results job:

  python scripts/post_mortem.py --week 5 --resend --no-email

Usage:
  # Preview on a temporary copy of the database
  python scripts/backfill_game_context.py --week 5 --season 2026 \\
      --snapshot data/odds_snapshots/ncaaf_20261002_073409.json \\
      --rankings data/rankings/rankings_2026-09-27.json \\
      --ratings data/ratings/sp_plus_2026-10-02.json \\
      --prompt-version cfb-deep-dive-3d1f3c7e --dry-run

  # For real (same arguments, without --dry-run)
"""

import argparse
import json
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.claude_runner import parse_stream
from src.config_loader import PROJECT_ROOT, load_config
from src.deep_dive import DEEP_DIVES_DIR, game_label
from src.game_context import build_analyzed_game, game_heading, game_numbers, load_rankings_file
from src.game_log import get_analyzed_games, log_analyzed_games
from src.pick_logger import DB_PATH, get_latest_session, get_picks
from src.ratings import load_saved_ratings
from src.schedule_check import fetch_espn_games

BACKFILL_LOG = PROJECT_ROOT / "data" / "archive" / "backfill_log.md"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record analyzed-game rows for a week run before the table existed.")
    parser.add_argument("--week", type=int, required=True)
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf"])
    parser.add_argument("--snapshot", required=True, help="The odds snapshot that week's run used")
    parser.add_argument("--rankings", required=True, help="The dated rankings copy that week's run used")
    parser.add_argument("--ratings", required=True, help="The dated SP+ copy that week's run used")
    parser.add_argument("--prompt-version", required=True, help="Version tag of the deep-dive prompt that run used")
    parser.add_argument("--dry-run", action="store_true", help="Work on a temporary copy of the database")
    return parser.parse_args()


def transcript_details(directory: Path, label: str) -> tuple[str, datetime | None]:
    """(model, analysis time) from a game's deep-dive transcript, or ('unknown', None)."""
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    files = sorted(directory.glob(f"*_{slug}_attempt*.jsonl"))
    if not files:
        return "unknown", None
    latest = files[-1]
    model = parse_stream(latest.read_text().splitlines()).model or "unknown"
    stamp = latest.name[:15]
    try:
        when = datetime.strptime(stamp, "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        when = None
    return model, when


def main() -> int:
    args = parse_args()
    db_path = None
    temp_dir = None
    if args.dry_run:
        temp_dir = Path(tempfile.mkdtemp(prefix="cfb-agent-backfill-"))
        db_path = temp_dir / "cfb_agent.db"
        shutil.copy(DB_PATH, db_path)
        print("\n  DRY RUN — writing to a temporary copy of the database.")

    session = get_latest_session(args.sport, args.week, args.season)
    if not session["games"]:
        print(f"\nERROR: no deep-dived games recorded for week {args.week}.")
        return 1
    with open(args.snapshot) as f:
        snapshot = json.load(f)
    snapshot_games = {g.get("id"): g for g in snapshot["games"]}
    snapshot_time = datetime.fromisoformat(snapshot["fetched_at"]) if snapshot.get("fetched_at") else None
    rankings_info = load_rankings_file(Path(args.rankings))
    ratings = load_saved_ratings(Path(args.ratings))
    picks = [p for p in get_picks(sport=args.sport, season=args.season, week=args.week, db_path=db_path)
             if p.pull_timing == "standard"]
    transcripts = DEEP_DIVES_DIR / f"{args.sport}_week_{args.week}_{args.season}"

    print(f"  Rankings: {rankings_info['poll']} poll dated {rankings_info['as_of']} ({len(rankings_info['teams'])} teams)")
    print(f"  {ratings.message}")
    print(f"  Odds snapshot: {Path(args.snapshot).name} (pulled {snapshot.get('fetched_at', '?')[:16]} UTC)")

    # ESPN's schedule for the days that run covered (it ran at this time)
    run_time = datetime.fromisoformat(get_session_time(args))
    try:
        espn_games = fetch_espn_games(run_time)
    except Exception as e:   # carry on without conferences
        print(f"  WARNING: ESPN's schedule could not be read ({e}); conference fields left blank.")
        espn_games = None

    bookmakers = load_config().get("odds_api", {}).get("bookmakers")
    records, problems = [], []
    for entry in session["games"]:
        game = snapshot_games.get(entry["game_id"])
        if game is None:
            problems.append(f"{entry['game']}: not in the snapshot, skipped")
            continue
        model, analyzed_at = transcript_details(transcripts, game_label(game))
        records.append(build_analyzed_game(
            game, args.sport, args.season, args.week, rankings_info, ratings, espn_games,
            pull_timing="standard",
            snapshot_time=snapshot_time,
            bookmaker_keys=bookmakers,
            fair_line=None,
            picks=[p for p in picks if p.game_id == entry["game_id"]],
            passes=[p for p in session["passes"] if p.get("game_id") == entry["game_id"]],
            scan_flagged=entry.get("scan_flagged"),
            model_version=model,
            prompt_version=args.prompt_version,
            analyzed_at=analyzed_at or run_time,
        ))

    written = log_analyzed_games(records, db_path)
    print(f"\n  Recorded {written} analyzed game(s) for week {args.week} "
          f"({len(records) - written} were already recorded).\n")
    for record in get_analyzed_games(args.sport, args.season, args.week, db_path):
        print(f"  - {game_heading(record)} [{record.away_conference or '?'} at {record.home_conference or '?'}; "
              f"scan {record.scan_flagged}; {record.model_version}]")
        print(f"      {game_numbers(record)}")
        print(f"      spread: {record.spread_decision or '-'} | total: {record.total_decision or '-'} | "
              f"moneyline: {record.moneyline_decision or '-'}")
    for problem in problems:
        print(f"  ! {problem}")

    if args.dry_run:
        shutil.rmtree(temp_dir, ignore_errors=True)
        return 0

    BACKFILL_LOG.parent.mkdir(parents=True, exist_ok=True)
    new_file = not BACKFILL_LOG.exists()
    with open(BACKFILL_LOG, "a", encoding="utf-8") as f:
        if new_file:
            f.write("# Backfill log\n\nRows added after the fact to tables that did not exist when a week was run. "
                    "No pick decision is ever changed.\n")
        f.write(
            f"\n## {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC — analyzed games, {args.sport} week "
            f"{args.week}, {args.season}\n\n"
            f"- Rows written: {written} (from the week's session record of {len(session['games'])} deep-dived games)\n"
            f"- Odds snapshot: {args.snapshot}\n- Rankings: {args.rankings}\n- SP+ ratings: {args.ratings}\n"
            f"- Prompt version: {args.prompt_version}\n- Conferences and neutral site: ESPN schedule, fetched now\n"
            f"- Fair lines: blank (the prompt did not ask for one yet; deep dives were not re-run)\n"
        )
    print(f"\n  Noted in {BACKFILL_LOG}")
    return 0


def get_session_time(args: argparse.Namespace) -> str:
    """When the week's latest session was recorded (ISO time)."""
    from src.pick_logger import _session_file
    with open(_session_file(args.sport, args.week, args.season, None)) as f:
        return json.load(f)["sessions"][-1]["logged_at"]


if __name__ == "__main__":
    sys.exit(main())
