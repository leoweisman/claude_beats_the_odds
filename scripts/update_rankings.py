#!/usr/bin/env python3
"""
Update Rankings — CFB Betting Analysis Agent

Refresh data/rankings.json with the current AP Top 25 (and CFP rankings,
once published) from ESPN's public rankings feed. Costs no API credits.

Usage:
  python scripts/update_rankings.py
"""

import logging
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.game_filter import load_rankings
from src.rankings import update_rankings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)


def main():
    status = update_rankings()
    print(f"\n  {status.message}")

    teams = load_rankings()
    if teams:
        print(f"\n  Current rankings (poll date {status.as_of[:10] or 'unknown'}):")
        for entry in teams:
            if isinstance(entry, str):
                print(f"       {entry}")
            else:
                print(f"    {entry.get('rank', ''):>2}  {entry.get('name', '?')}  [{entry.get('poll', '')}]")
    print()

    # Exit code 1 tells a calling script the rankings are stale
    sys.exit(0 if status.fresh else 1)


if __name__ == "__main__":
    main()
