#!/usr/bin/env python3
"""
Weekly Analysis Script — CFB Betting Analysis Agent

Main entry point for the weekly analysis workflow:
  1. Pull odds from The-Odds-API
  2. Filter games to in-scope matchups
  3. Display formatted odds for operator review
  4. Accept picks from the operator and log them

Usage:
  python scripts/weekly_analysis.py --week 5 --season 2026
  python scripts/weekly_analysis.py --week 0 --season 2026 --sport ncaab
  python scripts/weekly_analysis.py --week 5 --season 2026 --early-pull
"""

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

# Add project root to path so we can import src modules
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config_loader import load_config
from src.data_models import Pick
from src.game_filter import display_filtered_summary, filter_games
from src.odds_client import OddsClient, format_odds_display
from src.pick_logger import log_pick

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# Sport alias → full name for display
SPORT_NAMES = {
    "ncaaf": "College Football",
    "ncaab": "Men's College Basketball",
    "ncaaw": "Women's College Basketball",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Weekly betting analysis — pull odds and log picks."
    )
    parser.add_argument(
        "--week",
        type=int,
        required=True,
        help="Week number (0 for bowl/tournament games)",
    )
    parser.add_argument(
        "--season",
        type=int,
        required=True,
        help="Season year (e.g., 2026)",
    )
    parser.add_argument(
        "--sport",
        type=str,
        default="ncaaf",
        choices=["ncaaf", "ncaab", "ncaaw"],
        help="Sport to analyze (default: ncaaf)",
    )
    parser.add_argument(
        "--early-pull",
        action="store_true",
        help="Flag this as an early odds pull (non-standard timing)",
    )
    parser.add_argument(
        "--no-notify",
        action="store_true",
        help="Skip sending email notification after picks",
    )
    parser.add_argument(
        "--no-filter",
        action="store_true",
        help="Skip game filtering — show all available games",
    )
    return parser.parse_args()


def input_picks(
    games: list[dict],
    sport: str,
    week: int,
    season: int,
    pull_timing: str,
) -> list[Pick]:
    """
    Interactive pick entry — operator inputs picks one at a time.

    Type 'done' when finished, 'skip' to skip a pick, or 'quit' to
    exit without logging.
    """
    picks = []

    print("\n" + "=" * 50)
    print("  ENTER PICKS")
    print("  Type 'done' when finished, 'skip' to skip, 'quit' to exit")
    print("=" * 50)

    # Build a lookup of game_id → game for matching
    game_lookup = {}
    for g in games:
        game_lookup[g.get("id", "")] = g
        # Also index by team names for fuzzy matching
        home = g.get("home_team", "")
        away = g.get("away_team", "")
        game_lookup[home.lower()] = g
        game_lookup[away.lower()] = g

    while True:
        print("\n--- New Pick ---")

        # Get game selection
        team_input = input("Team name (or part of it): ").strip()
        if team_input.lower() == "done":
            break
        if team_input.lower() == "quit":
            print("Exiting without logging picks.")
            return []

        # Find matching game
        matched_game = None
        for g in games:
            home = g.get("home_team", "").lower()
            away = g.get("away_team", "").lower()
            if team_input.lower() in home or team_input.lower() in away:
                matched_game = g
                break

        if not matched_game:
            print(f"  No game found matching '{team_input}'. Try again.")
            continue

        home = matched_game.get("home_team", "")
        away = matched_game.get("away_team", "")
        game_id = matched_game.get("id", "unknown")
        print(f"  Matched: {away} @ {home}")

        # Get bet type
        bet_type = input("Bet type (spread/total/moneyline): ").strip().lower()
        if bet_type not in ("spread", "total", "moneyline"):
            print("  Invalid bet type. Skipping.")
            continue

        # Get selection
        selection = input("Selection (e.g., 'Illinois -3.5', 'Over 47.5', 'TCU ML'): ").strip()
        if not selection:
            print("  Empty selection. Skipping.")
            continue

        # Get odds
        try:
            odds = int(input("American odds (e.g., -110, +150): ").strip())
        except ValueError:
            print("  Invalid odds. Skipping.")
            continue

        # Get bookmaker
        bookmaker = input("Bookmaker (fanduel/draftkings/betmgm/caesars/fanatics): ").strip().lower()

        # Get unit size
        try:
            unit_size = float(input("Unit size (0.25, 0.5, 1.0, 1.5, 2.0): ").strip())
        except ValueError:
            print("  Invalid unit size. Skipping.")
            continue

        if unit_size > 2.0:
            print("  Max unit size is 2.0. Capping at 2.0.")
            unit_size = 2.0

        # Get confidence
        confidence = input("Confidence (low/medium/high/very_high/max): ").strip().lower()
        if confidence not in ("low", "medium", "high", "very_high", "max"):
            print("  Invalid confidence. Defaulting to 'medium'.")
            confidence = "medium"

        # Get reasoning
        reasoning = input("Reasoning (brief or paste full analysis): ").strip()

        # Get key factors
        factors_input = input("Key factors (comma-separated, or press Enter to skip): ").strip()
        key_factors = [f.strip() for f in factors_input.split(",") if f.strip()] if factors_input else []

        pick = Pick(
            game_id=game_id,
            sport=sport,
            week=week,
            season=season,
            home_team=home,
            away_team=away,
            pull_timing=pull_timing,
            bet_type=bet_type,
            selection=selection,
            odds=odds,
            bookmaker=bookmaker,
            unit_size=unit_size,
            confidence=confidence,
            reasoning=reasoning,
            key_factors=key_factors,
        )

        picks.append(pick)
        print(f"  Pick recorded: {selection} ({odds:+d}) — {unit_size}u {confidence}")

    return picks


def main():
    args = parse_args()

    sport = args.sport
    week = args.week
    season = args.season
    pull_timing = "early_pull" if args.early_pull else "standard"
    sport_name = SPORT_NAMES.get(sport, sport.upper())

    print(f"\n{'#'*60}")
    print(f"  WEEKLY ANALYSIS — {sport_name}")
    print(f"  Season {season}, Week {week}")
    print(f"  Pull timing: {pull_timing}")
    print(f"  {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"{'#'*60}")

    # Load config
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        sys.exit(1)

    # Initialize odds client
    client = OddsClient(config)

    # Pull odds
    print(f"\nPulling odds for {sport_name}...")
    try:
        games = client.fetch_odds(sport)
    except Exception as e:
        print(f"\nERROR pulling odds: {e}")
        print("Check your API key and internet connection.")
        sys.exit(1)

    if not games:
        print(f"\nNo games found for {sport}. The season may not be active.")
        sys.exit(0)

    credits = client.get_remaining_credits()
    if credits is not None:
        print(f"API credits remaining: {credits}")

    # Filter games (unless --no-filter)
    if args.no_filter:
        in_scope = games
    else:
        in_scope = filter_games(
            games, sport=sport, week=week, config=config, early_pull=args.early_pull
        )

    # Display results
    print(format_odds_display(in_scope, sport))
    print(display_filtered_summary(in_scope, len(games), sport, week))

    # Prompt for picks
    print("\n" + "-" * 60)
    print("  NEXT STEPS:")
    print("  1. Review the odds above")
    print("  2. Use Claude to analyze the in-scope games")
    print("  3. Enter your picks below (or type 'done' to finish)")
    print("-" * 60)

    picks = input_picks(in_scope, sport, week, season, pull_timing)

    if picks:
        print(f"\nLogging {len(picks)} pick(s)...")
        for pick in picks:
            log_pick(pick)

        print(f"\n  {len(picks)} pick(s) logged successfully!")

        # Summary
        total_units = sum(p.unit_size for p in picks)
        print(f"  Total exposure: {total_units:.2f} units")

        for p in picks:
            print(f"    - {p.selection} ({p.odds:+d}) {p.unit_size}u [{p.confidence}]")
    else:
        print("\nNo picks entered.")

    print("\nDone.")


if __name__ == "__main__":
    main()
