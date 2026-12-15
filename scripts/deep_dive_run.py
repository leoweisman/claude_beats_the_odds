#!/usr/bin/env python3
"""
Deep Dive Run — CFB Betting Analysis Agent

Run headless Claude deep dives on the games you name, show the picks,
and ASK before logging anything. This is the same deep-dive code the
scheduled weekly job uses.

Each deep dive starts a separate Claude session (about 2 minutes and
roughly 20-25 web lookups each) that can only search and read the web.

Usage:
  # Deep dive two games from the most recent odds snapshot
  python scripts/deep_dive_run.py --week 5 --season 2026 --teams "Colorado" "Houston"

  # Pull fresh odds first (3 API credits)
  python scripts/deep_dive_run.py --week 5 --season 2026 --teams "Iowa" --pull

  # Use a specific snapshot, and never offer to log
  python scripts/deep_dive_run.py --week 5 --season 2026 --teams "Iowa" \\
      --snapshot data/odds_snapshots/ncaaf_20261001_194613.json --no-log
"""

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.exchange_fees import fee_adjust_games
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MAX_TURNS, DEFAULT_MODEL, VALID_EFFORTS
from src.config_loader import load_config
from src.deep_dive import (
    DeepDiveResult,
    format_kickoff,
    game_label,
    kickoff_time,
    run_deep_dive,
)
from src.game_context import build_analyzed_game, deep_dive_prompt_version, load_rankings_file
from src.game_filter import load_rankings
from src.game_log import log_analyzed_games
from src.odds_client import SNAPSHOTS_DIR, OddsClient
from src.pick_logger import log_picks, log_session
from src.ratings import load_ratings
from src.schedule_check import load_espn_games
from src.team_names import match_strength

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run headless deep dives on named games and ask before logging."
    )
    parser.add_argument("--week", type=int, required=True, help="Week number")
    parser.add_argument("--season", type=int, required=True, help="Season year")
    parser.add_argument(
        "--teams",
        nargs="+",
        required=True,
        metavar="TEAM",
        help="One team per game to deep dive (e.g. --teams Colorado Houston)",
    )
    parser.add_argument("--sport", default="ncaaf", choices=["ncaaf"], help="Sport (default: ncaaf)")
    parser.add_argument("--snapshot", default="", help="Odds snapshot file to use (default: the most recent)")
    parser.add_argument("--pull", action="store_true", help="Pull fresh odds first (3 API credits)")
    parser.add_argument("--no-ratings", action="store_true", help="Don't put SP+ ratings in the prompts")
    parser.add_argument("--no-log", action="store_true", help="Show the picks but never offer to log them")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default: {DEFAULT_MODEL})")
    parser.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help="Turn cap per deep dive")
    parser.add_argument("--effort", default="", choices=["", *VALID_EFFORTS],
                        help=f"Claude effort level (default: analysis.deep_dive_effort in config, or {DEFAULT_DEEP_DIVE_EFFORT})")
    return parser.parse_args()


def load_games(args: argparse.Namespace) -> tuple[list[dict], str, datetime | None]:
    """Get the odds data: a fresh pull, a named snapshot, or the most recent snapshot.

    Returns:
        (games, snapshot path, when the snapshot was pulled)
    """
    if args.pull:
        client = OddsClient(load_config())
        games = client.fetch_odds(args.sport)
        print(f"  Pulled fresh odds. API credits remaining: {client.get_remaining_credits()}")
        return games, str(client.last_snapshot_path), datetime.now(timezone.utc)

    if args.snapshot:
        path = Path(args.snapshot)
    else:
        snapshots = sorted(SNAPSHOTS_DIR.glob(f"{args.sport}_*.json"))
        if not snapshots:
            print("\nERROR: No odds snapshots found. Run again with --pull.")
            sys.exit(1)
        path = snapshots[-1]

    with open(path) as f:
        snapshot = json.load(f)
    # Snapshots saved before the Novig fee fix (Dec 15, 2026) hold Novig's quoted prices
    snapshot["games"] = fee_adjust_games(snapshot.get("games", []), snapshot.get("fetched_at"))
    print(f"  Using odds snapshot {path.name} (pulled {snapshot.get('fetched_at', '?')[:16]} UTC)")
    try:
        pulled = datetime.fromisoformat(snapshot.get("fetched_at", ""))
    except ValueError:
        pulled = None
    return snapshot["games"], str(path), pulled


def find_game(team: str, games: list[dict]) -> dict | None:
    """Find the one upcoming game involving the named team."""
    now = datetime.now(timezone.utc)
    upcoming = [g for g in games if (kickoff_time(g) or now) > now]
    matches = [
        g for g in upcoming
        if max(match_strength(team, g.get("home_team", "")), match_strength(team, g.get("away_team", ""))) >= 2
    ]
    if not matches:
        return None
    # A team's next game is the one we want (the pull can include next week's too)
    return min(matches, key=lambda g: g.get("commence_time", ""))


def print_result(result: DeepDiveResult) -> None:
    """Show one deep dive's outcome."""
    print(f"\n  {result.label} — {format_kickoff(result.game)}")
    print(f"    Research: {result.research_summary}"
          f"{' (after a retry)' if result.attempts > 1 else ''}")
    for pick in result.picks:
        print(f"    PICK  {pick.bet_type}: {pick.selection} @ {pick.bookmaker} "
              f"({pick.odds:+d}) — {pick.unit_size}u [{pick.confidence}]")
        for factor in pick.key_factors[:3]:
            print(f"            - {factor}")
    for item in result.passes:
        print(f"    PASS  {item.get('bet_type', '')}: {item.get('reason', '')}")
    for message in result.rejected:
        print(f"    REJECTED  {message}")


def main():
    args = parse_args()
    print(f"\n{'#'*60}")
    print(f"  DEEP DIVES — Week {args.week}, {args.season}")
    print(f"{'#'*60}")

    try:
        games, snapshot_path, snapshot_time = load_games(args)
    except Exception as e:
        print(f"\nERROR loading odds: {e}")
        sys.exit(1)

    # Match each named team to a game
    chosen: list[dict] = []
    for team in args.teams:
        game = find_game(team, games)
        if game is None:
            print(f"\nERROR: No upcoming game found for '{team}' in the odds data.")
            sys.exit(1)
        if game not in chosen:
            chosen.append(game)
    print("\n  Games:")
    for game in chosen:
        print(f"    - {game_label(game)} — {format_kickoff(game)}")

    rankings = load_rankings()
    ratings = None
    if not args.no_ratings:
        ratings = load_ratings()
        print(f"\n  {ratings.message}")

    # Each deep dive judges its own game; it is told nothing about other picks
    results: list[DeepDiveResult] = []
    for game in chosen:
        print(f"\n  Running deep dive: {game_label(game)} (about 2 minutes)...")
        result = run_deep_dive(
            game,
            week=args.week,
            season=args.season,
            sport=args.sport,
            rankings=rankings,
            ratings=ratings,
            pull_timing="on_demand",
            model=args.model,
            max_turns=args.max_turns,
            effort=args.effort or load_config().get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT),
        )
        results.append(result)
        print_result(result)
        for note in result.notes:
            print(f"    NOTE  {note}")

    picks = [p for r in results for p in r.picks]
    passes = [p for r in results for p in r.passes]
    rejected = [m for r in results for m in r.rejected]

    print(f"\n{'='*60}")
    print(f"  {len(picks)} pick(s), {len(passes)} pass(es), {len(rejected)} rejected")
    print(f"  Total units: {sum(p.unit_size for p in picks):g}")
    cost = sum(r.run.cost_usd for r in results)
    turns = sum(r.run.num_turns for r in results)
    print(f"  Claude usage: {turns} turns, about ${cost:.2f} at API list prices (not billed on a subscription)")
    print(f"  Odds snapshot: {snapshot_path}")
    print(f"{'='*60}")

    # Interactive runs always ask before logging — picks can't be un-logged
    if args.no_log or not picks:
        print("\n  Nothing was logged.")
        return
    if not sys.stdin.isatty():
        print("\n  Nothing was logged (no one at the keyboard to confirm).")
        return

    answer = input(f"\n  Log these {len(picks)} pick(s)? This can't be undone. [y/N]: ").strip().lower()
    if answer != "y":
        print("  Nothing was logged.")
        return

    logged = log_picks(picks)
    log_session(args.sport, args.week, args.season, passes, rejected)
    print(f"\n  Logged {len(logged)} pick(s).")

    # Record each analyzed game's context, as the weekly job does
    espn_games, espn_warning = load_espn_games()
    if espn_warning:
        print(f"  {espn_warning} Conference details are blank.")
    rankings_info = load_rankings_file()
    records = [
        build_analyzed_game(
            r.game, args.sport, args.season, args.week, rankings_info, ratings, espn_games,
            pull_timing="on_demand", snapshot_time=snapshot_time,
            bookmaker_keys=load_config().get("odds_api", {}).get("bookmakers"),
            fair_line=r.fair_line, picks=r.picks, passes=r.passes,
            model_version=r.run.model or args.model, prompt_version=deep_dive_prompt_version("on_demand"),
            effort_level=r.run.effort, claude_code_version=r.run.claude_code_version,
        )
        for r in results if r.run.ok and r.run.research_calls > 0
    ]
    log_analyzed_games(records)
    print(f"  Recorded {len(records)} analyzed game(s) (rankings, SP+, conferences, fair line).")
    print("  To send the picks email:")
    print(f"    python scripts/send_picks_email.py --week {args.week} --season {args.season} --sport {args.sport}")


if __name__ == "__main__":
    main()
