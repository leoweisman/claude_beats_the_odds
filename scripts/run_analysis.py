#!/usr/bin/env python3
"""
Run Analysis — Orchestration Script

Pulls odds for one or more sports, generates analysis prompts for
each game, and writes them to a file that a Claude Code session
can work through.

Usage:
  # Tonight's March Madness games (both men's and women's)
  python scripts/run_analysis.py --sports ncaab ncaaw --round "Sweet 16" --season 2026

  # Just men's tournament
  python scripts/run_analysis.py --sports ncaab --round "Sweet 16" --season 2026

  # CFB weekly analysis (updates rankings, keeps ranked-team games this week)
  python scripts/run_analysis.py --sports ncaaf --week 5 --season 2026

  # CFB, also including a game outside the ranked-team filter
  python scripts/run_analysis.py --sports ncaaf --week 5 --season 2026 --include "Memphis"
"""

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.analysis_prompts import (
    build_cfb_deep_dive_prompt,
    build_cfb_scan_prompt,
    build_march_madness_prompt,
)
from src.config_loader import load_config
from src.game_filter import (
    filter_by_window,
    filter_games,
    find_rank,
    load_rankings,
    unmatched_ranked_teams,
)
from src.odds_client import OddsClient
from src.odds_formatter import format_odds_table
from src.rankings import update_rankings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

SPORT_NAMES = {
    "ncaaf": "College Football",
    "ncaab": "Men's College Basketball",
    "ncaaw": "Women's College Basketball",
}

OUTPUT_DIR = Path(__file__).parent.parent / "data"
EASTERN = ZoneInfo("America/New_York")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pull odds and generate analysis prompts for each game."
    )
    parser.add_argument(
        "--sports",
        nargs="+",
        default=["ncaab"],
        choices=["ncaaf", "ncaab", "ncaaw"],
        help="Sport(s) to pull odds for (default: ncaab)",
    )
    parser.add_argument(
        "--round",
        type=str,
        default="",
        help="Tournament round name (e.g., 'Sweet 16', 'Elite Eight')",
    )
    parser.add_argument("--week", type=int, default=0, help="Week number (default: 0)")
    parser.add_argument("--season", type=int, default=2026, help="Season year")
    parser.add_argument(
        "--seeds",
        type=str,
        default="",
        help="Path to a JSON file with team seeds (optional)",
    )
    parser.add_argument(
        "--include",
        nargs="+",
        default=[],
        metavar="TEAM",
        help="Football: team names to include even if unranked (e.g. --include Memphis)",
    )
    parser.add_argument(
        "--no-rankings-update",
        action="store_true",
        help="Football: use the existing data/rankings.json instead of refreshing it",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Output file for the analysis plan (default: stdout + data/analysis_plan.md)",
    )
    return parser.parse_args()


def load_seeds(seeds_path: str) -> dict[str, str]:
    """
    Load team seeds from a JSON file.

    Expected format: {"Houston Cougars": "#1", "Illinois Fighting Illini": "#2", ...}

    Returns empty dict if no file provided.
    """
    if not seeds_path:
        return {}
    path = Path(seeds_path)
    if not path.exists():
        logger.warning("Seeds file not found: %s", path)
        return {}
    with open(path) as f:
        return json.load(f)


def format_kickoff(game: dict) -> str:
    """Format a game's start time in Eastern time, e.g. 'Sat Oct 03, 3:30 PM ET'."""
    try:
        dt = datetime.fromisoformat(game.get("commence_time", "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return "time unknown"
    local = dt.astimezone(EASTERN)
    return f"{local.strftime('%a %b %d')}, {local.strftime('%I:%M %p').lstrip('0')} ET"


def main():
    args = parse_args()
    round_name = args.round or f"Week {args.week}"
    season = args.season
    seeds = load_seeds(args.seeds)

    # Load config and create client
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        sys.exit(1)

    client = OddsClient(config)

    # Collect all games across sports
    all_games: list[tuple[str, dict]] = []  # (sport, game)
    snapshot_paths: list[str] = []
    # Football only: ranking label per team name, and notes for the plan header
    ranks: dict[str, str] = {}
    football_notes: list[str] = []

    for sport in args.sports:
        sport_name = SPORT_NAMES.get(sport, sport.upper())
        print(f"\nPulling odds for {sport_name}...")

        try:
            games = client.fetch_odds(sport)
        except Exception as e:
            print(f"  ERROR pulling {sport}: {e}")
            continue

        if client.last_snapshot_path:
            snapshot_paths.append(str(client.last_snapshot_path))

        # Keep only games inside this run's time window
        in_window = filter_by_window(games, sport)

        if sport == "ncaaf":
            # Refresh rankings, then keep ranked-team games (plus any --include teams)
            if not args.no_rankings_update:
                status = update_rankings()
                print(f"  {status.message}")
                if not status.fresh:
                    football_notes.append(status.message)
            rankings = load_rankings()
            selected = filter_games(
                in_window,
                sport=sport,
                week=args.week,
                config=config,
                manual_overrides=args.include,
                rankings=rankings,
            )
            for game in selected:
                for team in (game.get("home_team", ""), game.get("away_team", "")):
                    ranks[team] = find_rank(team, rankings) or ""

            idle = unmatched_ranked_teams(rankings, in_window)
            if idle:
                note = (
                    "Ranked teams with no game in this window (bye week, or a name "
                    f"the filter didn't recognize): {', '.join(idle)}"
                )
                football_notes.append(note)
                print(f"  {note}")
            print(
                f"  Found {len(games)} total games, {len(in_window)} this week "
                f"not yet kicked off, {len(selected)} in scope"
            )
        else:
            selected = in_window
            print(f"  Found {len(games)} total games, {len(selected)} today/tomorrow")

        credits = client.get_remaining_credits()
        if credits is not None:
            print(f"  API credits remaining: {credits}")

        # Earliest kickoff first
        selected = sorted(selected, key=lambda g: g.get("commence_time", ""))
        for game in selected:
            all_games.append((sport, game))

    if not all_games:
        print("\nNo games found for this run. Check that the sport(s) are in season.")
        sys.exit(0)

    # Build the analysis plan
    plan_lines = []
    plan_lines.append(f"# Analysis Plan — {round_name}, {season}")
    plan_lines.append(f"")
    plan_lines.append(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    plan_lines.append(f"Sports: {', '.join(args.sports)}")
    plan_lines.append(f"Games: {len(all_games)}")
    for path in snapshot_paths:
        plan_lines.append(f"Odds snapshot: {path}")
    for note in football_notes:
        plan_lines.append(f"Note: {note}")
    plan_lines.append(f"")

    # Summary of games
    plan_lines.append(f"## Games to Analyze")
    plan_lines.append(f"")
    for i, (sport, game) in enumerate(all_games, 1):
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")
        if sport == "ncaaf":
            away_label = f"{ranks.get(away, '')} {away}".strip()
            home_label = f"{ranks.get(home, '')} {home}".strip()
            plan_lines.append(f"{i}. [CFB] {away_label} at {home_label} — {format_kickoff(game)}")
        else:
            sport_label = "M" if sport == "ncaab" else "W"
            home_seed = seeds.get(home, "")
            away_seed = seeds.get(away, "")
            plan_lines.append(f"{i}. [{sport_label}] {away_seed} {away} vs. {home_seed} {home}")

    plan_lines.append(f"")
    plan_lines.append(f"---")
    plan_lines.append(f"")

    # Football Phase 1: one scan prompt covering every in-scope game
    football_games = [game for sport, game in all_games if sport == "ncaaf"]
    if football_games:
        sections = []
        for game in football_games:
            home = game.get("home_team", "???")
            away = game.get("away_team", "???")
            away_label = f"{ranks.get(away, '')} {away}".strip()
            home_label = f"{ranks.get(home, '')} {home}".strip()
            sections.append(
                f"### {away_label} at {home_label}\n"
                f"Kickoff: {format_kickoff(game)}\n\n"
                f"{format_odds_table(game)}"
            )
        analysis_config = config.get("analysis", {})
        scan_prompt = build_cfb_scan_prompt(
            week=args.week,
            season=season,
            games_section="\n\n".join(sections),
            rankings_note=" ".join(football_notes),
            min_deep_dives=analysis_config.get("min_deep_dives", 3),
            max_deep_dives=analysis_config.get("max_deep_dives", 8),
        )
        plan_lines.append(f"## Phase 1: Scan of All College Football Games")
        plan_lines.append(f"")
        plan_lines.append(scan_prompt)
        plan_lines.append(f"")
        plan_lines.append(f"---")
        plan_lines.append(f"")
        plan_lines.append(f"## Phase 2: Deep Dives")
        plan_lines.append(f"")
        plan_lines.append(f"Use the prompt below for each game flagged in Phase 1.")
        plan_lines.append(f"")

    # Generate individual prompts
    for i, (sport, game) in enumerate(all_games, 1):
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")

        odds_table = format_odds_table(game)

        if sport in ("ncaab", "ncaaw"):
            prompt = build_march_madness_prompt(
                sport=sport,
                away_team=away,
                home_team=home,
                away_seed=seeds.get(away, "TBD"),
                home_seed=seeds.get(home, "TBD"),
                round_name=round_name,
                odds_table=odds_table,
            )
        else:
            prompt = build_cfb_deep_dive_prompt(
                away_team=away,
                home_team=home,
                week=args.week,
                season=season,
                kickoff=format_kickoff(game),
                odds_table=odds_table,
                away_rank=ranks.get(away, ""),
                home_rank=ranks.get(home, ""),
            )

        plan_lines.append(f"## Game {i}: {away} vs. {home} ({sport.upper()})")
        plan_lines.append(f"")
        plan_lines.append(f"<details>")
        plan_lines.append(f"<summary>Click to expand analysis prompt</summary>")
        plan_lines.append(f"")
        plan_lines.append(prompt)
        plan_lines.append(f"")
        plan_lines.append(f"</details>")
        plan_lines.append(f"")
        plan_lines.append(f"---")
        plan_lines.append(f"")

    # Write the plan
    plan_text = "\n".join(plan_lines)
    output_path = Path(args.output) if args.output else OUTPUT_DIR / "analysis_plan.md"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(plan_text)

    print(f"\n{'='*60}")
    print(f"  ANALYSIS PLAN GENERATED")
    print(f"  {len(all_games)} game(s) across {len(args.sports)} sport(s)")
    print(f"  Written to: {output_path}")
    print(f"{'='*60}")

    # Also print the game list to stdout
    print(f"\n  Games to analyze:")
    for i, (sport, game) in enumerate(all_games, 1):
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")
        sport_label = sport.upper()
        if sport == "ncaaf":
            away_label = f"{ranks.get(away, '')} {away}".strip()
            home_label = f"{ranks.get(home, '')} {home}".strip()
            print(f"    {i}. [{sport_label}] {away_label} at {home_label} — {format_kickoff(game)}")
        else:
            home_seed = seeds.get(home, "")
            away_seed = seeds.get(away, "")
            print(f"    {i}. [{sport_label}] {away_seed} {away} vs. {home_seed} {home}")

    print(f"\n  The analysis plan with full prompts is at:")
    print(f"    {output_path}")
    print(f"\n  Tell Claude Code: 'Read data/analysis_plan.md and work through each game.'")


if __name__ == "__main__":
    main()
