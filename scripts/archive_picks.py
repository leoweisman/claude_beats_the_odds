#!/usr/bin/env python3
"""
Archive Picks — CFB Betting Analysis Agent

Move a week's picks out of the live log into the archive, so the week can
be run fresh. Nothing is deleted: the rows go to the `picks_archive` table,
the files go to a dated folder under data/archive/, and a full copy of the
database is saved there first.

Usage:
  python scripts/archive_picks.py --sport ncaaf --season 2026 --week 5 \\
      --label reset-before-first-run --reason "Rehearsal picks, archived before the first live run"

  # Several weeks or sports: repeat --target SPORT:SEASON:WEEK
  python scripts/archive_picks.py --target ncaaf:2026:5 --target ncaab:2026:0 \\
      --label reset-before-first-run --reason "..."
"""

import argparse
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.archive import archive_picks, copy_database, new_archive_folder
from src.backup import backup_database
from src.pick_logger import get_picks


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Move picks to the archive (nothing is deleted).")
    parser.add_argument("--sport", choices=["ncaaf", "ncaab", "ncaaw"])
    parser.add_argument("--season", type=int)
    parser.add_argument("--week", type=int)
    parser.add_argument("--target", action="append", default=[], metavar="SPORT:SEASON:WEEK",
                        help="A week to archive; repeat for several")
    parser.add_argument("--label", required=True, help="Short name for the archive folder")
    parser.add_argument("--reason", required=True, help="Why these picks are being archived")
    parser.add_argument("--yes", action="store_true", help="Don't ask for confirmation")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    targets = []
    for text in args.target:
        sport, season, week = text.split(":")
        targets.append((sport, int(season), int(week)))
    if args.sport and args.season is not None and args.week is not None:
        targets.append((args.sport, args.season, args.week))
    if not targets:
        print("\nERROR: Give --sport/--season/--week or at least one --target SPORT:SEASON:WEEK.")
        return 1

    print("\n  To be archived:")
    for sport, season, week in targets:
        picks = get_picks(sport=sport, season=season, week=week)
        print(f"    - {sport}, {season}, week {week}: {len(picks)} pick(s), "
              f"{sum(p.unit_size for p in picks):g} units")

    if not args.yes:
        if not sys.stdin.isatty() or input("\n  Move these to the archive? [y/N]: ").strip().lower() != "y":
            print("  Nothing was changed.")
            return 0

    backup = backup_database()
    folder = new_archive_folder(args.label)
    database_copy = copy_database(folder)
    print(f"\n  Database backed up to {backup}")
    print(f"  Full copy kept at {database_copy}")

    for sport, season, week in targets:
        result = archive_picks(sport, season, week, args.reason, folder)
        print(f"  {sport} week {week}, {season}: {result.picks_archived} pick(s), "
              f"{result.games_archived} analyzed game(s) and {len(result.files_moved)} file(s) "
              f"moved to the archive")
        for path in result.files_moved:
            print(f"      {path.relative_to(folder)}")
    print(f"\n  Archive folder: {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
