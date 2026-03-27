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

  # CFB weekly analysis
  python scripts/run_analysis.py --sports ncaaf --week 5 --season 2026
"""

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.analysis_prompts import build_march_madness_prompt
from src.config_loader import load_config
from src.odds_client import OddsClient
from src.odds_formatter import format_odds_table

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


def filter_todays_games(games: list[dict]) -> list[dict]:
    """
    Filter to only games happening today (or within the next 24 hours).

    This avoids pulling futures/contingent lines for later rounds.
    """
    now = datetime.now(timezone.utc)
    today_games = []

    for game in games:
        commence = game.get("commence_time", "")
        if not commence:
            continue
        try:
            dt = datetime.fromisoformat(commence.replace("Z", "+00:00"))
            # Include games within the next 36 hours
            hours_away = (dt - now).total_seconds() / 3600
            if -6 <= hours_away <= 36:
                today_games.append(game)
        except (ValueError, AttributeError):
            continue

    return today_games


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

    for sport in args.sports:
        sport_name = SPORT_NAMES.get(sport, sport.upper())
        print(f"\nPulling odds for {sport_name}...")

        try:
            games = client.fetch_odds(sport)
        except Exception as e:
            print(f"  ERROR pulling {sport}: {e}")
            continue

        # Filter to today's games
        todays = filter_todays_games(games)
        print(f"  Found {len(games)} total games, {len(todays)} today/tomorrow")

        credits = client.get_remaining_credits()
        if credits is not None:
            print(f"  API credits remaining: {credits}")

        for game in todays:
            all_games.append((sport, game))

    if not all_games:
        print("\nNo games found for today. Check that the sport(s) are in season.")
        sys.exit(0)

    # Build the analysis plan
    plan_lines = []
    plan_lines.append(f"# Analysis Plan — {round_name}, {season}")
    plan_lines.append(f"")
    plan_lines.append(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    plan_lines.append(f"Sports: {', '.join(args.sports)}")
    plan_lines.append(f"Games: {len(all_games)}")
    plan_lines.append(f"")

    # Summary of games
    plan_lines.append(f"## Games to Analyze")
    plan_lines.append(f"")
    for i, (sport, game) in enumerate(all_games, 1):
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")
        sport_label = "M" if sport == "ncaab" else ("W" if sport == "ncaaw" else "CFB")
        home_seed = seeds.get(home, "")
        away_seed = seeds.get(away, "")
        plan_lines.append(f"{i}. [{sport_label}] {away_seed} {away} vs. {home_seed} {home}")

    plan_lines.append(f"")
    plan_lines.append(f"---")
    plan_lines.append(f"")

    # Generate individual prompts
    prompts: list[str] = []
    for i, (sport, game) in enumerate(all_games, 1):
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")
        sport_name = SPORT_NAMES.get(sport, sport)

        home_seed = seeds.get(home, "TBD")
        away_seed = seeds.get(away, "TBD")

        odds_table = format_odds_table(game)

        if sport in ("ncaab", "ncaaw"):
            prompt = build_march_madness_prompt(
                sport=sport,
                away_team=away,
                home_team=home,
                away_seed=away_seed,
                home_seed=home_seed,
                round_name=round_name,
                odds_table=odds_table,
            )
        else:
            # CFB — use a simpler format for now
            prompt = f"Deep dive: {away} at {home} — {round_name}\n\n{odds_table}"

        prompts.append(prompt)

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
        home_seed = seeds.get(home, "")
        away_seed = seeds.get(away, "")
        print(f"    {i}. [{sport_label}] {away_seed} {away} vs. {home_seed} {home}")

    print(f"\n  The analysis plan with full prompts is at:")
    print(f"    {output_path}")
    print(f"\n  Tell Claude Code: 'Read data/analysis_plan.md and work through each game.'")


if __name__ == "__main__":
    main()
