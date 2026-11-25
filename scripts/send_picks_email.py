#!/usr/bin/env python3
"""
Send Picks Email — CFB Betting Analysis Agent

Load logged picks for a given week/sport and send (or preview)
an email summary.

Usage:
  # Preview without sending
  python scripts/send_picks_email.py --week 0 --season 2026 --sport ncaab --dry-run

  # Send for real
  python scripts/send_picks_email.py --week 0 --season 2026 --sport ncaab

  # Include round name in subject line
  python scripts/send_picks_email.py --week 0 --season 2026 --sport ncaab --round "Sweet 16"

  # Use sample data for testing the email format
  python scripts/send_picks_email.py --sample --dry-run

  # The Thursday follow-up email for a week
  python scripts/send_picks_email.py --week 6 --season 2026 --sport ncaaf --followup
"""

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import get_arm
from src.data_models import Pick
from src.notifier import send_picks_email
from src.game_log import get_analyzed_games
from src.pick_logger import get_latest_session, get_picks

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send or preview an email summary of logged picks."
    )
    parser.add_argument("--week", type=int, default=0, help="Week number")
    parser.add_argument("--season", type=int, default=2026, help="Season year")
    parser.add_argument("--followup", action="store_true",
                        help="Send the Thursday follow-up email (default: the main weekly email)")
    parser.add_argument(
        "--sport",
        type=str,
        default="ncaaf",
        choices=["ncaaf", "ncaab", "ncaaw"],
        help="Sport (default: ncaaf)",
    )
    parser.add_argument(
        "--round",
        type=str,
        default="",
        help="Round name for subject line (e.g., 'Sweet 16')",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the email without sending",
    )
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"],
                        help="Which arm's picks (default: control)")
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Use sample data instead of loading from database",
    )
    return parser.parse_args()


def _build_sample_picks() -> tuple[list[Pick], list[dict]]:
    """Build sample picks and passes for testing email formatting."""
    picks = [
        Pick(
            game_id="sample_001",
            sport="ncaab",
            week=0,
            season=2026,
            home_team="Houston Cougars",
            away_team="Illinois Fighting Illini",
            bet_type="spread",
            selection="Illinois +2.5",
            odds=-105,
            bookmaker="BetMGM",
            unit_size=1.0,
            confidence="high",
            reasoning=(
                "Illinois brings the more dynamic offensive attack to this matchup, "
                "averaging 1.12 points per possession in tournament play. Houston's "
                "defense is elite, but they've struggled against teams that can shoot "
                "from the perimeter — Illinois ranks 15th nationally in 3PT%. "
                "The 2.5-point spread feels thin for a game between two top-10 "
                "KenPom teams on a neutral floor."
            ),
            key_factors=[
                "Illinois 15th in 3PT% vs. Houston's perimeter defense vulnerabilities",
                "Neutral floor negates Houston's home-court advantage",
                "Illinois 7-2 ATS as underdogs this season",
                "KenPom has this as essentially a coin flip (51-49 Houston)",
            ],
        ),
        Pick(
            game_id="sample_001",
            sport="ncaab",
            week=0,
            season=2026,
            home_team="Houston Cougars",
            away_team="Illinois Fighting Illini",
            bet_type="total",
            selection="Under 139.5",
            odds=-102,
            bookmaker="FanDuel",
            unit_size=0.5,
            confidence="medium",
            reasoning=(
                "Both teams rank in the top 25 in adjusted defensive efficiency per "
                "KenPom. Houston especially controls tempo, averaging just 64 "
                "possessions per game. Illinois is slightly faster at 68, but in "
                "tournament play both teams have trended toward grinding, "
                "low-possession games. The total of 139.5 assumes ~70 possessions "
                "at ~1.0 PPP each, which feels high given these defenses."
            ),
            key_factors=[
                "Both teams top-25 in adjusted defensive efficiency",
                "Houston averages only 64 possessions/game",
                "Tournament games tend to be slower and more deliberate",
            ],
        ),
    ]

    passes = [
        {
            "game": "St. John's vs. Duke",
            "reason": "Duke -6.5 feels right given their tournament form. No edge on side or total.",
        },
    ]

    return picks, passes


def main():
    args = parse_args()
    arm = get_arm(args.arm)

    rejected: list[str] = []
    notes: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    games = []
    deferrals: list[dict] = []

    if args.sample:
        picks, passes = _build_sample_picks()
        sport = "ncaab"
        week = 0
        season = 2026
        round_name = "Sweet 16"
    else:
        sport = args.sport
        week = args.week
        season = args.season
        round_name = args.round

        stage = "followup" if args.followup else "main"
        timing = "followup" if args.followup else "standard"
        db = None if arm.is_control else arm.db_path
        picks = [p for p in get_picks(sport=sport, season=season, week=week, db_path=db)
                 if (p.pull_timing == "followup") == args.followup]

        # Passes and rejected picks come from the latest recorded session of that kind
        session = get_latest_session(sport, week, season, None if arm.is_control else arm.picks_dir, stage=stage)
        passes = session["passes"]
        rejected = session["rejected"]
        notes = session["notes"]
        sections = session["sections"]
        games = [g for g in get_analyzed_games(sport, season, week, db) if g.pull_timing == timing]
        deferrals = session["deferrals"]

        if not picks and not passes and not rejected:
            print(f"\nNothing found for {sport}, week {week}, season {season}.")
            print("Log some picks first, or use --sample to test with sample data.")
            sys.exit(0)

    # Load config for real sends
    config = None
    if not args.dry_run:
        from src.config_loader import load_config
        try:
            config = load_config()
        except FileNotFoundError as e:
            print(f"\nERROR: {e}")
            sys.exit(1)

    send_picks_email(
        picks=picks,
        passes=passes,
        sport=sport,
        week=week,
        season=season,
        round_name=round_name,
        config=config,
        dry_run=args.dry_run,
        rejected=rejected,
        notes=notes,
        sections=sections,
        games=games,
        deferrals=deferrals,
        subject_suffix=" — Thursday follow-up" if args.followup else "",
        no_picks_text="No picks from this follow-up." if args.followup else "No picks this week.",
        arm_label="" if args.sample or sport != "ncaaf" else arm.label,
    )


if __name__ == "__main__":
    main()
