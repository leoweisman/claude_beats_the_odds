#!/usr/bin/env python3
"""
Manual Game Lookup — CFB Betting Analysis Agent

Look up odds for a specific matchup by team names.

Usage:
  python scripts/manual_lookup.py "Memphis" "Tulane" --week 5 --season 2026
  python scripts/manual_lookup.py "St. Johns" "Duke" --sport ncaab --week 0 --season 2026
  python scripts/manual_lookup.py "Memphis" "Tulane" --odds-only
"""

import argparse
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config_loader import load_config
from src.odds_client import OddsClient, format_odds_display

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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Look up odds for a specific game by team names."
    )
    parser.add_argument(
        "team1",
        type=str,
        help="First team name (or partial match)",
    )
    parser.add_argument(
        "team2",
        type=str,
        help="Second team name (or partial match)",
    )
    parser.add_argument(
        "--week",
        type=int,
        default=0,
        help="Week number (default: 0)",
    )
    parser.add_argument(
        "--season",
        type=int,
        default=datetime.now().year,
        help="Season year (default: current year)",
    )
    parser.add_argument(
        "--sport",
        type=str,
        default="ncaaf",
        choices=["ncaaf", "ncaab", "ncaaw"],
        help="Sport (default: ncaaf)",
    )
    parser.add_argument(
        "--odds-only",
        action="store_true",
        help="Just display odds — skip analysis prompts",
    )
    return parser.parse_args()


def find_matching_game(
    games: list[dict], team1: str, team2: str
) -> dict | None:
    """
    Find a game matching both team names (fuzzy, case-insensitive).

    Args:
        games: List of game dicts from the API.
        team1: First team name or partial.
        team2: Second team name or partial.

    Returns:
        Matching game dict, or None if no match found.
    """
    def normalize(s: str) -> str:
        """Lowercase and strip punctuation for fuzzy matching."""
        return re.sub(r"[^a-z0-9 ]", "", s.lower())

    t1 = normalize(team1)
    t2 = normalize(team2)

    for game in games:
        home = normalize(game.get("home_team", ""))
        away = normalize(game.get("away_team", ""))

        # Check if both search terms appear across the two team names
        teams = [home, away]
        t1_match = any(t1 in team for team in teams)
        t2_match = any(t2 in team for team in teams)

        if t1_match and t2_match:
            return game

    return None


def main():
    args = parse_args()

    sport = args.sport
    sport_name = SPORT_NAMES.get(sport, sport.upper())

    print(f"\n  Looking up: {args.team1} vs {args.team2} ({sport_name})")

    # Load config
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        sys.exit(1)

    # Pull all odds for this sport
    client = OddsClient(config)

    print(f"  Pulling odds from The-Odds-API...")
    try:
        games = client.fetch_odds(sport, save_snapshot=False)
    except Exception as e:
        print(f"\nERROR pulling odds: {e}")
        sys.exit(1)

    credits = client.get_remaining_credits()
    if credits is not None:
        print(f"  API credits remaining: {credits}")

    if not games:
        print(f"\n  No games found for {sport}. The season may not be active.")
        sys.exit(0)

    # Find the matching game
    match = find_matching_game(games, args.team1, args.team2)

    if not match:
        print(f"\n  No game found matching '{args.team1}' vs '{args.team2}'.")
        print(f"  Available games ({len(games)}):")
        for g in games:
            print(f"    - {g.get('away_team', '?')} @ {g.get('home_team', '?')}")
        sys.exit(0)

    # Display the matched game's odds
    print(format_odds_display([match], sport))

    if args.odds_only:
        print("  (--odds-only mode — skipping analysis prompt)")
        return

    # Display analysis prompt suggestion
    home = match.get("home_team", "")
    away = match.get("away_team", "")
    print("-" * 60)
    print("  ANALYSIS SUGGESTION:")
    print(f"  Ask Claude to analyze {away} @ {home}")
    print("  Include: recent performance, injuries, situational factors,")
    print("  line value assessment, and a pick recommendation.")
    print("-" * 60)


if __name__ == "__main__":
    main()
